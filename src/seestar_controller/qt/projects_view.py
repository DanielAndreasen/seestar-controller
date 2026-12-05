"""The Projects view — the PySide6 port of the GTK ``ui.views.ProjectsView``
(removed in pyside6-migration ticket 11; this is its port, ticket 12).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.project_controller`) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

A thin observer over a pure
:class:`~seestar_controller.ui.project_controller.ProjectController` (the
app passes its shared instance via
:func:`seestar_controller.qt.views.build_view`; a fresh one over a default
:class:`~seestar_controller.ui.state.AppState` is created when omitted, so
the view also constructs standalone):

- a **current-project banner** on top (name + path, or a hint that no
  project is open) and a dim **project-root** line (pointing to Settings
  when the root is not configured and the default is in use, and shown in
  red with the Settings hint when the root exists but is unusable);
- a list of the projects (name, path, created-at from the
  :class:`~seestar_controller.store.ProjectSummary`), one row each with an
  **Open** button and a destructive **Delete** button (deletes through the
  controller — refused while the project is open, the current project is
  closed first); the current project's row carries a "current" badge;
- a **New project** area: a name :class:`QLineEdit` + a **Create project**
  button (creates via the controller and opens the new project — it becomes
  current; a missing project root is created on demand) + an inline status
  label for errors (duplicate / invalid name / unwritable root — the root
  errors carry a hint pointing to Settings);
- a **stored-data browser**: one row per session of the current project —
  id, open/closed status, per-kind frame counts, and **Stitch mosaic** /
  **Stack subs** / **Session report** buttons — followed by one row per
  stored frame (kind, id, jd, exposure, target), all read from the project
  store via :func:`~seestar_controller.store.list_sessions` /
  :func:`~seestar_controller.store.list_frames`. The browser works in
  offline mode exactly like in connected mode (no live session needed);
  the actions run on the main loop through ``invoke_on_main`` (the store
  connection is main-thread-bound, like every analysis controller's store
  call) and write their products back into the project
  (:func:`~seestar_controller.mosaic.stitch_session` →
  ``mosaics/<session>.fits``,
  :func:`~seestar_controller.stacking.stack_session_subs` → a new
  ``kind='stack'`` frame in ``stacks/<session>/``,
  :func:`~seestar_controller.report.generate_report` →
  ``reports/<session>.html``), reporting the outcome (or the error) in the
  data status label. Each **frame row is a button** — clicking it opens the
  frame in the shared image viewer
  (:meth:`~seestar_controller.enhance.viewer_controller.ViewerController.open_stack`
  — any kind, subs included) on the main loop through ``invoke_on_main``
  and, when the app passes ``show_view``, switches to the Enhance view so
  the opened frame is visible immediately.

The view re-renders on every controller event (it registers as a listener,
marshalled onto the Qt main thread). It also listens to the shared observe
controller's **frame-stored** events — every frame the session capture
stores into the current project mid-night re-renders the stored-data
browser live (observing ticket 07).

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
    QLineEdit,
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
from seestar_controller.report import generate_report, report_path
from seestar_controller.stacking import stack_session_subs
from seestar_controller.store import KINDS, list_frames, list_sessions
from seestar_controller.store.errors import ProjectError
from seestar_controller.ui.project_controller import ProjectController, ProjectEvent
from seestar_controller.ui.state import AppState

logger = logging.getLogger(__name__)


def _direct_invoke(callback: Callable[[], None]) -> None:
    """Direct call (no QApplication — pure unit tests with fakes)."""
    callback()


class ProjectsView(QWidget):
    """The Projects page: current-project banner + root line + project list
    (open/delete) + new-project area + the stored-data browser, all driven
    by a pure :class:`~seestar_controller.ui.project_controller.ProjectController`.

    - ``project_controller`` — the app's shared controller (a fresh one over
      a default :class:`AppState` is created when omitted — it only resolves
      the default paths, no file I/O);
    - ``observe_controller`` — the shared observe controller whose
      frame-stored events re-render the stored-data browser live during a
      night (observing ticket 07; ``None`` when standalone);
    - ``invoke_on_main`` — marshals the stored-data actions / frame-row
      opens onto the main loop (the app binds a zero-timer WITH the
      ``QApplication`` as context; standalone/tests call directly);
    - ``viewer_controller`` — the shared image-viewer controller the frame
      rows open frames in (a fresh one is created when omitted);
    - ``show_view`` — optional ``show_view(view_id)`` callback (the app
      passes its view switch): called with the Enhance view's id after a
      frame row opened a frame in the viewer.
    """

    view_id = "projects"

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
        #: per-row Open buttons, rebuilt with the list
        self._row_buttons: list[QPushButton] = []
        #: per-row Delete buttons, rebuilt with the list
        self._row_delete_buttons: list[QPushButton] = []
        #: per-row "current" badges, rebuilt with the list
        self._row_badges: list[QLabel] = []
        #: per-session browser records, rebuilt with the sessions list
        self._session_records: list[dict[str, Any]] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # current-project banner + project-root line
        self._current_label = QLabel("")
        self._current_label.setWordWrap(True)
        layout.addWidget(self._current_label)
        self._root_label = QLabel("")
        self._root_label.setWordWrap(True)
        self._root_label.setStyleSheet("color: #9a9996;")
        layout.addWidget(self._root_label)

        # the project list
        self._list = QListWidget()
        self._list.setMinimumHeight(160)
        scrolled = QScrollArea()
        scrolled.setWidgetResizable(True)
        scrolled.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scrolled.setWidget(self._list)
        layout.addWidget(scrolled, stretch=1)

        # new-project area: name entry + Create button + inline status
        new_layout = QHBoxLayout()
        self._name_entry = QLineEdit()
        self._name_entry.setPlaceholderText("Project name (e.g. 'M 42')")
        self._name_entry.setObjectName("projectNameEntry")
        new_layout.addWidget(self._name_entry, stretch=1)
        self._create_button = QPushButton("Create project")
        self._create_button.setObjectName("createProjectButton")
        self._create_button.setToolTip(
            "Create a new project under the project root and open it"
        )
        self._create_button.clicked.connect(self._on_create_clicked)
        new_layout.addWidget(self._create_button)
        layout.addLayout(new_layout)
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._status_label)

        # the stored-data browser of the current project
        self._data_label = QLabel("")
        self._data_label.setWordWrap(True)
        self._data_label.setStyleSheet("font-weight: bold;")
        layout.addWidget(self._data_label)
        self._sessions_list = QListWidget()
        scrolled_data = QScrollArea()
        scrolled_data.setWidgetResizable(True)
        scrolled_data.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scrolled_data.setWidget(self._sessions_list)
        layout.addWidget(scrolled_data, stretch=2)
        self._data_status_label = QLabel("")
        self._data_status_label.setWordWrap(True)
        self._data_status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._data_status_label)

        self._project_controller.add_listener(self._on_project_event)
        if self._observe_controller is not None:
            # observing ticket 07: live stored-data refresh while a night runs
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
        the stored-data browser live (``None`` when standalone)."""
        return self._observe_controller

    @property
    def viewer_controller(self) -> ViewerController:
        """The shared image-viewer controller the stored-data frame rows open
        frames in."""
        return self._viewer_controller

    @property
    def list_widget(self) -> QListWidget:
        """The project list."""
        return self._list

    @property
    def current_label(self) -> QLabel:
        """The current-project banner label."""
        return self._current_label

    @property
    def root_label(self) -> QLabel:
        """The project-root line."""
        return self._root_label

    @property
    def name_entry(self) -> QLineEdit:
        """The new-project name entry."""
        return self._name_entry

    @property
    def create_button(self) -> QPushButton:
        """The Create project button."""
        return self._create_button

    @property
    def status_label(self) -> QLabel:
        """The inline status label (errors in red, success in green)."""
        return self._status_label

    def row_count(self) -> int:
        """The number of project rows currently rendered."""
        return self._list.count()

    def row_widget(self, index: int) -> QWidget:
        """The row widget at ``index``."""
        item = self._list.item(index)
        assert item is not None
        widget = self._list.itemWidget(item)
        assert widget is not None
        return widget

    def row_label(self, index: int) -> str:
        """The main label text of the row at ``index`` (the project name)."""
        return self.row_widget(index).findChild(QLabel, "rowName").text()

    def row_subtitle(self, index: int) -> str:
        """The subtitle of the row at ``index`` (path + created-at)."""
        return self.row_widget(index).findChild(QLabel, "rowSubtitle").text()

    def is_current_row(self, index: int) -> bool:
        """Whether the row at ``index`` carries the "current" badge."""
        return self._row_badges[index].isVisibleTo(self)

    def click_open(self, index: int) -> None:
        """Click the Open button of the row at ``index``."""
        self._row_buttons[index].click()

    def click_delete(self, index: int) -> None:
        """Click the Delete button of the row at ``index``."""
        self._row_delete_buttons[index].click()

    # -- stored-data browser helpers (also used by the widget tests) ---------------

    @property
    def data_label(self) -> QLabel:
        """The stored-data section label."""
        return self._data_label

    @property
    def sessions_list(self) -> QListWidget:
        """The sessions/frames browser list."""
        return self._sessions_list

    @property
    def data_status_label(self) -> QLabel:
        """The status label for the stored-data action buttons (Stitch
        mosaic / Stack subs / Session report)."""
        return self._data_status_label

    def session_count(self) -> int:
        """The number of session rows currently rendered in the browser."""
        return len(self._session_records)

    def session_id(self, index: int) -> str:
        """The session id of the browser row at ``index``."""
        return str(self._session_records[index]["session_id"])

    def session_row_title(self, index: int) -> str:
        """The title label of the session row at ``index``."""
        return self._session_records[index]["title_label"].text()

    def session_row_subtitle(self, index: int) -> str:
        """The subtitle (started-at + frame counts) of the session row."""
        return self._session_records[index]["subtitle_label"].text()

    def frame_row_count(self, index: int) -> int:
        """The number of frame rows listed under the session at ``index``."""
        return len(self._session_records[index]["frame_labels"])

    def frame_row_label(self, index: int, frame: int) -> str:
        """The label of the ``frame``-th frame row under session ``index``."""
        return self._session_records[index]["frame_labels"][frame]

    def frame_button(self, index: int, frame: int) -> QPushButton:
        """The clickable frame row (a button) of the ``frame``-th frame under
        session ``index`` — clicking it opens the frame in the image viewer."""
        return self._session_records[index]["frame_buttons"][frame]

    def click_frame(self, index: int, frame: int) -> None:
        """Click the ``frame``-th frame row under session ``index`` (opens the
        frame in the image viewer)."""
        self.frame_button(index, frame).click()

    def stitch_button(self, index: int) -> QPushButton:
        """The Stitch mosaic button of the session at ``index``."""
        return self._session_records[index]["stitch_button"]

    def stack_subs_button(self, index: int) -> QPushButton:
        """The Stack subs button of the session at ``index``."""
        return self._session_records[index]["stack_button"]

    def report_button(self, index: int) -> QPushButton:
        """The Session report button of the session at ``index``."""
        return self._session_records[index]["report_button"]

    def click_stitch(self, index: int) -> None:
        """Click the Stitch mosaic button of the session at ``index``."""
        self.stitch_button(index).click()

    def click_stack_subs(self, index: int) -> None:
        """Click the Stack subs button of the session at ``index``."""
        self.stack_subs_button(index).click()

    def click_report(self, index: int) -> None:
        """Click the Session report button of the session at ``index``."""
        self.report_button(index).click()

    # -- rendering ------------------------------------------------------------------

    def _on_destroyed(self) -> None:
        """Teardown: stop observing the project controller and the observe
        controller's frame-stored events (the GTK original removed its
        listeners on destroy)."""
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
                logger.debug("projects view callback on a destroyed widget")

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
        mid-night -> re-render the stored-data browser on the main loop (via
        ``invoke_on_main``, like every store call), so the new frame row and
        the session's live subs/stacks counts appear without reopening the
        project."""
        self._marshal(self._rebuild_data)

    def _rebuild(self) -> None:
        """Re-render the banner, root line, project list, and the stored-data
        browser from the controller."""
        self._list.clear()
        self._row_buttons = []
        self._row_delete_buttons = []
        self._row_badges = []
        current = self._project_controller.current
        for summary in self._project_controller.projects:
            self._append_row(summary, current)
        if current is not None:
            self._current_label.setText(f"Current project: {current.name} ({current.path})")
            self._current_label.setStyleSheet("")
        else:
            self._current_label.setText(
                "No project open — create or open one below; "
                "new data is saved into the current project."
            )
            self._current_label.setStyleSheet("color: #9a9996;")
        self._render_root_label()
        self._rebuild_data()

    def _rebuild_data(self) -> None:
        """Re-render the stored-data browser (sessions + frames) from the
        current project's store."""
        self._sessions_list.clear()
        self._session_records = []
        current = self._project_controller.current
        if current is None:
            self._data_label.setText(
                "Stored data — open a project to browse its sessions & frames"
            )
            return
        self._data_label.setText(
            f"Stored data — sessions & frames of {current.name} "
            "(read from the project store; works offline)"
        )
        for session in list_sessions(current):
            self._append_session(current, session)

    def _append_session(self, project: Any, session: Any) -> None:
        """Append one session row (id, status, frame counts, Stitch mosaic +
        Stack subs + Session report buttons) plus one row per stored frame
        to the browser."""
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
            lambda _checked=False, sid=session.id: self._on_data_action("stitch", sid)
        )
        stack_button = QPushButton("Stack subs")
        stack_button.setToolTip(
            "Median-combine this session's subs into a new stack frame "
            "(stored under stacks/<session>/, from the stored frames)"
        )
        stack_button.clicked.connect(
            lambda _checked=False, sid=session.id: self._on_data_action("stack_subs", sid)
        )
        report_button = QPushButton("Session report")
        report_button.setToolTip(
            f"Generate the HTML session report at "
            f"{report_path(project, session.id)} (from the stored data)"
        )
        report_button.clicked.connect(
            lambda _checked=False, sid=session.id: self._on_data_action("report", sid)
        )
        box.addWidget(stitch_button)
        box.addWidget(stack_button)
        box.addWidget(report_button)
        item = QListWidgetItem()
        item.setSizeHint(row.sizeHint())
        self._sessions_list.addItem(item)
        self._sessions_list.setItemWidget(item, row)

        frame_labels: list[str] = []
        frame_buttons: list[QPushButton] = []
        for frame in frames:
            exposure = f"{frame.exposure:g} s" if frame.exposure is not None else "?"
            target = frame.target or ""
            label = (
                f"    {frame.kind} #{frame.id} · jd {frame.jd:.5f} · "
                f"{exposure} · {target}"
            )
            frame_labels.append(label)
            # the frame row is a button — clicking it opens the frame in the
            # image viewer (any kind, subs included)
            frame_button = QPushButton(label)
            frame_button.setObjectName("frameRow")
            frame_button.setToolTip(
                f"Open this {frame.kind} (frame #{frame.id}) in the "
                "image viewer (Enhance view)"
            )
            frame_button.setFlat(True)
            frame_button.setStyleSheet("color: #9a9996; text-align: left;")
            frame_button.clicked.connect(
                lambda _checked=False, fid=frame.id: self._on_frame_clicked(fid)
            )
            frame_buttons.append(frame_button)
            frame_item = QListWidgetItem()
            frame_item.setSizeHint(frame_button.sizeHint())
            self._sessions_list.addItem(frame_item)
            self._sessions_list.setItemWidget(frame_item, frame_button)
        self._session_records.append(
            {
                "session_id": session.id,
                "title_label": title_label,
                "subtitle_label": subtitle_label,
                "stitch_button": stitch_button,
                "stack_button": stack_button,
                "report_button": report_button,
                "frame_labels": frame_labels,
                "frame_buttons": frame_buttons,
            }
        )

    def _render_root_label(self) -> None:
        """Render the project-root line: the root in use, the "not set —
        using the default" hint (pointing to Settings) when the setting is
        unset, or a red error line (with the Settings hint) when the root
        exists but is unusable."""
        root = self._project_controller.root
        root_error = self._project_controller.root_error
        if root_error is not None:
            self._root_label.setText(f"Project root problem: {root_error}")
            self._root_label.setStyleSheet("color: #c01c28;")
        elif self._project_controller.state.get_setting("project_root").strip():
            self._root_label.setText(f"Project root: {root}")
            self._root_label.setStyleSheet("color: #9a9996;")
        else:
            self._root_label.setText(
                f"Project root not set — using the default {root} "
                "(created on demand; set a project root in Settings)"
            )
            self._root_label.setStyleSheet("color: #9a9996;")

    def _append_row(self, summary: Any, current: Any) -> None:
        """Append one project row (name, path + created-at, current badge,
        Open + Delete buttons)."""
        row = QWidget()
        box = QHBoxLayout(row)
        box.setContentsMargins(12, 6, 12, 6)
        box.setSpacing(8)
        labels = QVBoxLayout()
        labels.setSpacing(2)
        name_label = QLabel(summary.name)
        name_label.setObjectName("rowName")
        subtitle_label = QLabel(f"{summary.path} · created {summary.created_at}")
        subtitle_label.setObjectName("rowSubtitle")
        subtitle_label.setStyleSheet("color: #9a9996;")
        subtitle_label.setWordWrap(True)
        labels.addWidget(name_label)
        labels.addWidget(subtitle_label)
        box.addLayout(labels, stretch=1)
        is_current = current is not None and Path(current.path) == summary.path
        badge = QLabel("current")
        badge.setObjectName("rowBadge")
        badge.setStyleSheet("color: #26a269;")
        badge.setVisible(is_current)
        box.addWidget(badge)
        open_button = QPushButton("Open")
        open_button.setToolTip(f"Open {summary.name} as the current project")
        open_button.clicked.connect(
            lambda _checked=False, path=summary.path: self._on_open_clicked(path)
        )
        box.addWidget(open_button)
        self._row_buttons.append(open_button)
        # delete the project (and all its data); refused while the project
        # is open (the current one is closed first)
        delete_button = QPushButton("Delete")
        delete_button.setToolTip(
            f"Delete {summary.name} and all its data "
            "(refused while the project is open)"
        )
        delete_button.clicked.connect(
            lambda _checked=False, path=summary.path: self._on_delete_clicked(path)
        )
        box.addWidget(delete_button)
        self._row_delete_buttons.append(delete_button)
        self._row_badges.append(badge)
        item = QListWidgetItem()
        item.setSizeHint(row.sizeHint())
        self._list.addItem(item)
        self._list.setItemWidget(item, row)

    # -- actions ----------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        if error:
            self._status_label.setStyleSheet("color: #c01c28;")
        elif text:
            self._status_label.setStyleSheet("color: #26a269;")
        else:
            self._status_label.setStyleSheet("color: #9a9996;")

    def _on_create_clicked(self) -> None:
        """Create button: create + open through the controller; inline error
        on failure (duplicate/invalid name, unwritable root — the root errors
        carry the Settings hint)."""
        name = self._name_entry.text().strip()
        try:
            project = self._project_controller.create_project(name)
        except (ProjectError, ValueError, OSError) as exc:
            # re-render the root line too: an unusable root shows there as well
            self._render_root_label()
            self._set_status(str(exc), error=True)
            return
        self._name_entry.setText("")
        self._set_status(
            f"created and opened {project.name} ({project.path})", error=False
        )

    def _on_open_clicked(self, path: Any) -> None:
        """Open button: open the project at ``path`` through the controller;
        inline error on failure (missing/invalid project)."""
        try:
            project = self._project_controller.open_project(path)
        except (ProjectError, ValueError, OSError) as exc:
            self._set_status(str(exc), error=True)
            return
        self._set_status(f"opened {project.name} ({project.path})", error=False)

    def _on_delete_clicked(self, path: Any) -> None:
        """Delete button: delete the project at ``path`` through the
        controller — the store refuses while the project is open, and
        deleting the current project closes it first and clears
        ``last_project``; inline error on failure. The list re-renders via
        the controller event on success."""
        try:
            deleted = self._project_controller.delete_project(path)
        except (ProjectError, ValueError, OSError) as exc:
            self._set_status(str(exc), error=True)
            return
        self._set_status(f"deleted {deleted}", error=False)

    # -- stored-data actions ---------------------------------------------------------

    def _set_data_status(self, text: str, *, error: bool) -> None:
        """Set the data status label (errors in red, success in green)."""
        self._data_status_label.setText(text)
        if error:
            self._data_status_label.setStyleSheet("color: #c01c28;")
        elif text:
            self._data_status_label.setStyleSheet("color: #26a269;")
        else:
            self._data_status_label.setStyleSheet("color: #9a9996;")

    def _on_data_action(self, kind: str, session_id: str) -> None:
        """Stored-data action button (Stitch mosaic / Stack subs / Session
        report): run the action on the main loop via the injected
        ``invoke_on_main`` (a zero-timer WITH the ``QApplication`` as context
        object) — the store connection is main-thread-bound, exactly like the
        analysis controllers' store calls — so the action is main-loop safe
        and works offline (store only, no link layer, no live session). Never
        raises."""
        self._invoke_on_main(self._guarded(lambda: self._run_data_action(kind, session_id)))

    def _run_data_action(self, kind: str, session_id: str) -> None:
        """Run one stored-data action on the current project and report the
        outcome in the data status label; writes the product back into the
        project (``mosaics/<session>.fits`` / a new ``kind='stack'`` frame
        under ``stacks/<session>/`` / ``reports/<session>.html``). The
        stitched mosaic is then opened in the Enhance view (it is a
        file-based product, not a ``frames`` row, so it is opened by path).
        Never raises — failures are surfaced inline."""
        project = self._project_controller.current
        if project is None:
            self._set_data_status("no project open", error=True)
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
            elif kind == "stack_subs":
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
                self._set_data_status(message, error=False)
            else:
                path = generate_report(project, session_id)
                self._set_data_status(
                    f"session report of {session_id} → {path}", error=False
                )
        except Exception as exc:  # noqa: BLE001 - surfaced inline, never raised
            self._set_data_status(f"{kind} of {session_id} failed: {exc}", error=True)

    # -- frame rows -> image viewer ---------------------------------------------------

    def _on_frame_clicked(self, frame_id: int) -> None:
        """A stored-data frame row was clicked: open the frame in the shared
        image viewer on the main loop via the injected ``invoke_on_main``
        (the store connection is main-thread-bound, exactly like the
        stored-data actions above). Never raises."""
        self._invoke_on_main(self._guarded(lambda: self._open_frame_in_viewer(frame_id)))

    def _open_frame_in_viewer(self, frame_id: int) -> None:
        """Open frame ``frame_id`` of the current project in the shared viewer
        controller (any kind — subs included) and, when the app passed
        ``show_view``, switch to the Enhance view so the frame is visible.
        Reports the outcome in the data status label; never raises."""
        self._open_in_viewer(
            lambda viewer: viewer.open_stack(frame_id), f"frame {frame_id}"
        )

    def _open_in_viewer(self, open_entry: Any, subject: str, *, ok_message: str | None = None) -> None:
        """Open an entry of the current project in the shared viewer
        controller — ``open_entry(viewer)`` is called after making sure the
        viewer has the current project set — and, when the app passed
        ``show_view``, switch to the Enhance view so the entry is visible.
        Reports the outcome in the data status label; never raises."""
        project = self._project_controller.current
        if project is None:
            self._set_data_status("no project open", error=True)
            return
        viewer = self._viewer_controller
        try:
            if viewer.project is None or Path(viewer.project.path) != Path(project.path):
                viewer.set_project(project)
            open_entry(viewer)
        except EnhanceError as exc:
            self._set_data_status(f"cannot open {subject}: {exc}", error=True)
            return
        self._set_data_status(
            ok_message if ok_message is not None else f"opened {subject} in the image viewer",
            error=False,
        )
        if self._show_view is not None:
            self._show_view("enhance")
