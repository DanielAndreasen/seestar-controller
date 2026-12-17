"""The Stacking page widget — Image ▸ Stacking (ui-layout ticket 04).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.state`) or eagerly by the package ``__init__``
— the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

ui-layout ticket 04 turns the new ``stacking`` navigation entry (a
placeholder since ui-layout ticket 01) into the real Image ▸ Stacking
page. The page carries the data-preparation actions that USED to live on
the Projects page's stored-data session rows — nothing is duplicated, the
actions MOVED here:

- one row per session of the open project — id, open/closed status, and
  per-kind frame counts — with a **Stack subs** button (median-combine
  the session's subs into a new ``kind='stack'`` frame written back into
  the project via
  :func:`~seestar_controller.stacking.stack_session_subs` →
  ``stacks/<session>/``) and a **Stitch mosaic** button (stitch the
  session's tile stacks into ``mosaics/<session>.fits`` via
  :func:`~seestar_controller.mosaic.stitch_session`, then open the mosaic
  in the shared image viewer and switch to the Enhance view);
- a status label reporting each action's outcome (or error) inline.

The Projects page keeps project lifecycle (create/open/import/delete),
session browsing and the session report; the frame rows there still open
frames in the shared viewer.

The view is a thin observer over a pure
:class:`~seestar_controller.ui.project_controller.ProjectController` (the
app passes its shared instance via
:func:`seestar_controller.qt.views.build_view`; a fresh one over a default
:class:`~seestar_controller.ui.state.AppState` is created when omitted, so
the view also constructs standalone). It re-renders on every controller
event (registered as a listener, marshalled onto the Qt main thread) and on
the shared observe controller's **frame-stored** events, so frames stored
mid-night re-render the session rows live (observing ticket 07).

The actions run on the main loop through the injected ``invoke_on_main``
(the store connection is main-thread-bound, like every analysis
controller's store call) and work offline exactly like connected (store
only, no live session needed).

Threading/destroyed-widget contract (the ticket-05..11 review lesson): the
injected ``invoke_on_main`` is a zero-timer WITH the ``QApplication`` as
context object, and every marshalled callback is wrapped in a
``try/except RuntimeError`` guard at every call site, so a queued callback
that outlives the widget (destroyed meanwhile) cannot crash the main loop.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.enhance import EnhanceError, ViewerController
from seestar_controller.mosaic import mosaic_path, stitch_session
from seestar_controller.observing.observe_controller import ObserveController
from seestar_controller.stacking import stack_session_subs
from seestar_controller.store import KINDS, list_frames, list_sessions
from seestar_controller.ui.project_controller import ProjectController, ProjectEvent
from seestar_controller.ui.state import AppState

logger = logging.getLogger(__name__)


def _direct_invoke(callback: Callable[[], None]) -> None:
    """Direct call (no QApplication — pure unit tests with fakes)."""
    callback()


class StackingView(QWidget):
    """The Image ▸ Stacking page: one row per session of the open project
    (id, status, frame counts) with **Stack subs** / **Stitch mosaic**
    buttons, driven by a pure
    :class:`~seestar_controller.ui.project_controller.ProjectController`.

    - ``project_controller`` — the app's shared controller (a fresh one over
      a default :class:`AppState` is created when omitted — it only resolves
      the default paths, no file I/O);
    - ``observe_controller`` — the shared observe controller whose
      frame-stored events re-render the session rows live during a night
      (observing ticket 07; ``None`` when standalone);
    - ``invoke_on_main`` — marshals the actions onto the main loop (the app
      binds a zero-timer WITH the ``QApplication`` as context; standalone/
      tests call directly);
    - ``viewer_controller`` — the shared image-viewer controller the
      stitched mosaic is opened in (a fresh one is created when omitted);
    - ``show_view`` — optional ``show_view(view_id)`` callback (the app
      passes its view switch): called with the Enhance view's id after a
      stitch opened the mosaic in the viewer.
    """

    view_id = "stacking"

    def __init__(
        self,
        project_controller: ProjectController | None = None,
        *,
        observe_controller: ObserveController | None = None,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        viewer_controller: ViewerController | None = None,
        show_view: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._main_thread_id = threading.get_ident()
        self._project_controller = (
            project_controller
            if project_controller is not None
            else ProjectController(AppState())
        )
        self._observe_controller = observe_controller
        self._invoke_on_main = invoke_on_main or _direct_invoke
        self._viewer_controller = (
            viewer_controller if viewer_controller is not None else ViewerController()
        )
        self._show_view = show_view
        #: per-session records, rebuilt with the sessions list
        self._session_records: list[dict[str, Any]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self._header_label = QLabel("")
        self._header_label.setWordWrap(True)
        self._header_label.setStyleSheet("font-weight: bold;")
        layout.addWidget(self._header_label)

        self._sessions_list = QListWidget()
        scrolled = QScrollArea()
        scrolled.setWidgetResizable(True)
        scrolled.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scrolled.setWidget(self._sessions_list)
        layout.addWidget(scrolled, stretch=1)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._status_label)

        self._project_controller.add_listener(self._on_project_event)
        if self._observe_controller is not None:
            # observing ticket 07: live session-row refresh while a night runs
            self._observe_controller.add_frame_listener(self._on_frame_stored)
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._rebuild()

    # -- public helpers (also used by the widget tests) ---------------------------

    @property
    def controller(self) -> ProjectController:
        """The pure-layer project controller backing this view."""
        return self._project_controller

    @property
    def observe_controller(self) -> ObserveController | None:
        """The shared observe controller whose frame-stored events re-render
        the session rows live (``None`` when standalone)."""
        return self._observe_controller

    @property
    def viewer_controller(self) -> ViewerController:
        """The shared image-viewer controller the stitched mosaic opens in."""
        return self._viewer_controller

    @property
    def header_label(self) -> QLabel:
        """The page header (names the open project, or the no-project hint)."""
        return self._header_label

    @property
    def sessions_list(self) -> QListWidget:
        """The sessions list."""
        return self._sessions_list

    @property
    def status_label(self) -> QLabel:
        """The status label for the Stack subs / Stitch mosaic actions."""
        return self._status_label

    def session_count(self) -> int:
        """The number of session rows currently rendered."""
        return len(self._session_records)

    def session_id(self, index: int) -> str:
        """The session id of the row at ``index``."""
        return str(self._session_records[index]["session_id"])

    def session_row_title(self, index: int) -> str:
        """The title label of the session row at ``index``."""
        return self._session_records[index]["title_label"].text()

    def session_row_subtitle(self, index: int) -> str:
        """The subtitle (started-at + frame counts) of the session row."""
        return self._session_records[index]["subtitle_label"].text()

    def stack_subs_button(self, index: int) -> QPushButton:
        """The Stack subs button of the session at ``index``."""
        return self._session_records[index]["stack_button"]

    def stitch_button(self, index: int) -> QPushButton:
        """The Stitch mosaic button of the session at ``index``."""
        return self._session_records[index]["stitch_button"]

    def click_stack_subs(self, index: int) -> None:
        """Click the Stack subs button of the session at ``index``."""
        self.stack_subs_button(index).click()

    def click_stitch(self, index: int) -> None:
        """Click the Stitch mosaic button of the session at ``index``."""
        self.stitch_button(index).click()

    # -- rendering ------------------------------------------------------------------

    def _on_destroyed(self) -> None:
        """Teardown: stop observing the project controller and the observe
        controller's frame-stored events."""
        self._project_controller.remove_listener(self._on_project_event)
        if self._observe_controller is not None:
            self._observe_controller.remove_frame_listener(self._on_frame_stored)

    def _guarded(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Wrap ``fn`` in a ``try/except RuntimeError`` guard, so a queued
        callback that outlives this widget (destroyed meanwhile) cannot
        crash the main loop (the ticket-05..11 review lesson)."""

        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("stacking view callback on a destroyed widget")

        return run

    def _marshal(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when called from a
        worker thread. The callback is wrapped in the ``try/except
        RuntimeError`` guard at EVERY call site."""
        run = self._guarded(fn)
        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_project_event(self, event: ProjectEvent) -> None:
        """Controller listener: projects and/or current changed -> re-render."""
        self._marshal(self._rebuild)

    def _on_frame_stored(self, event: Any) -> None:
        """Observe-controller frame-stored listener (observing ticket 07):
        the session capture stored a frame into the current project
        mid-night -> re-render the session rows on the main loop (via
        ``invoke_on_main``, like every store call), so the new frame is
        reflected in the counts without reopening the project."""
        self._marshal(self._rebuild)

    def _rebuild(self) -> None:
        """Re-render the header and the session rows from the controller."""
        self._sessions_list.clear()
        self._session_records = []
        current = self._project_controller.current
        if current is None:
            self._header_label.setText(
                "Stacking — open a project on the Projects page to stack its "
                "sessions' subs or stitch mosaics"
            )
            self._header_label.setStyleSheet("color: #9a9996;")
            return
        self._header_label.setText(
            f"Stacking — sessions of {current.name} "
            "(stack subs / stitch mosaics from the stored frames; works offline)"
        )
        self._header_label.setStyleSheet("font-weight: bold;")
        for session in list_sessions(current):
            self._append_session(current, session)

    def _append_session(self, project: Any, session: Any) -> None:
        """Append one session row (id, status, frame counts, Stitch mosaic +
        Stack subs buttons)."""
        frames = list_frames(project, session_id=session.id)
        counts = {kind: 0 for kind in KINDS}
        for frame in frames:
            counts[frame.kind] = counts.get(frame.kind, 0) + 1
        status = "open" if session.ended_at is None else "closed"
        title = f"{session.id} — {status}"
        subtitle = (
            f"started {session.started_at} · {counts.get('sub', 0)} subs · "
            f"{counts.get('stack', 0)} stacks · {counts.get('enhanced', 0)} enhanced"
        )
        row = QWidget()
        box = QHBoxLayout(row)
        box.setContentsMargins(12, 6, 12, 6)
        box.setSpacing(8)
        labels = QVBoxLayout()
        labels.setSpacing(2)
        title_label = QLabel(title)
        title_label.setObjectName("sessionTitle")
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("sessionSubtitle")
        subtitle_label.setStyleSheet("color: #9a9996;")
        subtitle_label.setWordWrap(True)
        labels.addWidget(title_label)
        labels.addWidget(subtitle_label)
        box.addLayout(labels, stretch=1)
        stitch_button = QPushButton("Stitch mosaic")
        stitch_button.setToolTip(
            f"Stitch this session's tile stacks into "
            f"{mosaic_path(project, session.id)} (from the stored frames) "
            "and open the mosaic in the Enhance view"
        )
        stitch_button.clicked.connect(
            lambda _checked=False, sid=session.id: self._on_action("stitch", sid)
        )
        stack_button = QPushButton("Stack subs")
        stack_button.setToolTip(
            "Median-combine this session's subs into a new stack frame "
            "(stored under stacks/<session>/, from the stored frames)"
        )
        stack_button.clicked.connect(
            lambda _checked=False, sid=session.id: self._on_action("stack_subs", sid)
        )
        box.addWidget(stitch_button)
        box.addWidget(stack_button)
        item = QListWidgetItem()
        item.setSizeHint(row.sizeHint())
        self._sessions_list.addItem(item)
        self._sessions_list.setItemWidget(item, row)
        self._session_records.append(
            {
                "session_id": session.id,
                "title_label": title_label,
                "subtitle_label": subtitle_label,
                "stitch_button": stitch_button,
                "stack_button": stack_button,
            }
        )

    # -- actions ----------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool) -> None:
        """Set the status label (errors in red, success in green)."""
        self._status_label.setText(text)
        if error:
            self._status_label.setStyleSheet("color: #c01c28;")
        elif text:
            self._status_label.setStyleSheet("color: #26a269;")
        else:
            self._status_label.setStyleSheet("color: #9a9996;")

    def _on_action(self, kind: str, session_id: str) -> None:
        """Stack subs / Stitch mosaic button: run the action on the main loop
        via the injected ``invoke_on_main`` (a zero-timer WITH the
        ``QApplication`` as context object) — the store connection is
        main-thread-bound, exactly like the analysis controllers' store
        calls — so the action is main-loop safe and works offline (store
        only, no link layer, no live session). Never raises."""
        self._invoke_on_main(self._guarded(lambda: self._run_action(kind, session_id)))

    def _run_action(self, kind: str, session_id: str) -> None:
        """Run one stacking action on the current project and report the
        outcome in the status label; writes the product back into the
        project (a new ``kind='stack'`` frame under ``stacks/<session>/``
        / ``mosaics/<session>.fits``). The stitched mosaic is then opened in
        the Enhance view (it is a file-based product, not a ``frames`` row,
        so it is opened by path). Never raises — failures are surfaced
        inline."""
        project = self._project_controller.current
        if project is None:
            self._set_status("no project open", error=True)
            return
        try:
            if kind == "stitch":
                path = stitch_session(project, session_id)
                self._open_in_viewer(
                    lambda viewer: viewer.open_path(path),
                    f"mosaic {path}",
                    ok_message=(
                        f"stitched mosaic of {session_id} → {path} · "
                        "opened in the image viewer"
                    ),
                )
            else:
                result = stack_session_subs(project, session_id)
                message = (
                    f"stacked {result.n_subs} subs of {session_id} → "
                    f"stack #{result.frame.id} ({result.frame.path})"
                )
                if result.field_rotation_deg is not None:
                    message += (
                        f" · field rotation {result.field_rotation_deg:.1f}° over the "
                        "session"
                    )
                    if result.derotated:
                        message += (
                            f" — subs derotated before combining "
                            f"(max {result.max_derotation_deg:.1f}°)"
                        )
                if result.rotation_warning is not None:
                    message += f" · WARNING: {result.rotation_warning}"
                self._set_status(message, error=False)
                # the new stack frame is a stored frame of the session now —
                # refresh the counts
                self._rebuild()
        except Exception as exc:  # noqa: BLE001 - surfaced inline, never raised
            self._set_status(f"{kind} of {session_id} failed: {exc}", error=True)

    # -- stitched mosaic -> image viewer ------------------------------------------------

    def _open_in_viewer(self, open_entry: Any, subject: str, *, ok_message: str) -> None:
        """Open an entry of the current project in the shared viewer
        controller — ``open_entry(viewer)`` is called after making sure the
        viewer has the current project set — and, when the app passed
        ``show_view``, switch to the Enhance view so the entry is visible.
        Reports the outcome in the status label; never raises."""
        project = self._project_controller.current
        if project is None:
            self._set_status("no project open", error=True)
            return
        viewer = self._viewer_controller
        try:
            if viewer.project is None or Path(viewer.project.path) != Path(project.path):
                viewer.set_project(project)
            open_entry(viewer)
        except EnhanceError as exc:
            self._set_status(f"cannot open {subject}: {exc}", error=True)
            return
        self._set_status(ok_message, error=False)
        if self._show_view is not None:
            self._show_view("enhance")
