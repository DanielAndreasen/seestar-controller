"""The session log dialog — the PySide6 port of
:mod:`seestar_controller.observing.session_log_dialog` (pyside6-migration
ticket 10).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.observing.capture`) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterpart of the GTK :class:`~seestar_controller.observing.session_log_dialog.SessionLogDialog`:
a :class:`QDialog` listing the
:class:`~seestar_controller.observing.capture.SessionCapture`'s event log
(goto / stack / errors / frames stored, with timestamps, oldest first) plus a
summary line with the session id and the frames stored in the session. It is
opened from the Observe view's "Session log" button and refreshes itself
while open (it registers as a log listener; notifications are marshalled onto
the Qt main thread through the injected ``invoke_on_main`` — a zero-timer
WITH the ``QApplication`` as context object — with the ``try/except
RuntimeError`` destroyed-widget guard in :meth:`_marshal`; the listener is
removed when the dialog closes).

At the bottom it embeds the
:class:`~seestar_controller.qt.report_panel.SessionReportPanel` (the ported
session-report panel): the per-session **Generate report** / **Export PDF**
actions (worker thread + Qt-main-thread marshalling, saved into the project,
opened via :class:`QDesktopServices`) and the list of the session's saved
reports.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.link.frames import KIND_STACK, KIND_SUB
from seestar_controller.observing.capture import KIND_ERROR, LogEvent, SessionCapture
from seestar_controller.store.frames import list_frames

from .report_panel import OpenUri, SessionReportPanel
from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: Item-data role marking an error event row.
_ROLE_ERROR = int(Qt.ItemDataRole.UserRole)

_ERROR_COLOR = QColor("#c01c28")


class SessionLogDialog(QDialog):
    """The per-session log: a summary line (session, events, frames stored)
    over one row per :class:`~.capture.LogEvent` (oldest first), with the
    embedded session-report panel at the bottom.

    Constructed with the pure :class:`~.capture.SessionCapture`; show it with
    :meth:`show`. :meth:`refresh` rebuilds the summary + rows (the Refresh
    button, and automatically on every new log event while the dialog is
    open).

    - ``capture`` — the pure session capture whose log is listed;
    - ``open_uri`` — how a generated/saved report is opened (forwarded to the
      report panel; default: :class:`QDesktopServices`);
    - ``invoke_on_main`` — marshals listener notifications onto the Qt main
      thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main` —
      a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        capture: SessionCapture,
        *,
        open_uri: OpenUri | None = None,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Session log — {capture.session_id}")
        self.resize(640, 480)
        self._capture = capture
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._row_texts: list[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # header row: Refresh + Close
        header = QHBoxLayout()
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip("Reload the event log and the frames summary")
        self._refresh_button.clicked.connect(lambda _c=False: self.refresh())
        header.addWidget(self._refresh_button)
        header.addStretch(1)
        close_button = QPushButton("Close")
        close_button.clicked.connect(self.close)
        header.addWidget(close_button)
        layout.addLayout(header)

        self._summary_label = QLabel("")
        self._summary_label.setStyleSheet("color: #9a9996;")
        self._summary_label.setWordWrap(True)
        layout.addWidget(self._summary_label)

        self._list = QListWidget()
        layout.addWidget(self._list, stretch=1)

        # the per-session report actions + saved reports list (worker thread +
        # Qt-main-thread marshalling inside the panel)
        self._report_panel = SessionReportPanel(
            capture.project,
            capture.session_id,
            open_uri=open_uri,
            invoke_on_main=self._invoke_on_main,
            parent=self,
        )
        layout.addWidget(self._report_panel)

        capture.add_listener(self._on_event)
        self.finished.connect(lambda _r: self._on_closed())
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_closed())
        self.refresh()

    # -- public helpers (also used by the widget tests) ------------------------

    @property
    def capture(self) -> SessionCapture:
        """The capture this dialog lists."""
        return self._capture

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button."""
        return self._refresh_button

    @property
    def summary_label(self) -> QLabel:
        """The summary line (session, events, frames stored)."""
        return self._summary_label

    @property
    def report_panel(self) -> SessionReportPanel:
        """The embedded session-report panel (Generate report / Export PDF +
        saved reports of this session)."""
        return self._report_panel

    @property
    def list_widget(self) -> QListWidget:
        """The event-rows list."""
        return self._list

    def rows(self) -> tuple[QListWidgetItem, ...]:
        """The current event rows, oldest first."""
        return tuple(
            self._list.item(index) for index in range(self._list.count())
        )

    def row_count(self) -> int:
        """The number of listed events."""
        return len(self._row_texts)

    def row_label(self, index: int) -> str:
        """The rendered text of row ``index`` (head caption | body)."""
        return self._row_texts[index]

    def refresh(self) -> None:
        """Rebuild the summary + rows from the capture's log and the
        session's stored frames."""
        self._refresh_summary()
        self._list.clear()
        self._row_texts = []
        for event in self._capture.events():
            item, text = self._build_row(event)
            self._row_texts.append(text)
            self._list.addItem(item)

    # -- internals ---------------------------------------------------------------

    def _refresh_summary(self) -> None:
        """The summary line: session id, event count, frames stored in the
        session (best-effort — a store problem must not break the dialog)."""
        capture = self._capture
        try:
            frames = list_frames(capture.project, capture.session_id)
            subs = sum(1 for frame in frames if frame.kind == KIND_SUB)
            stacks = sum(1 for frame in frames if frame.kind == KIND_STACK)
            frames_text = f"{len(frames)} frame(s) stored ({subs} sub, {stacks} stack)"
        except Exception:
            logger.debug("could not list the session frames", exc_info=True)
            frames_text = "frames unavailable"
        self._summary_label.setText(
            f"session {capture.session_id} — {len(capture.events())} event(s), {frames_text}"
        )

    def _build_row(self, event: LogEvent) -> tuple[QListWidgetItem, str]:
        """One log row: a dim caption line (time · kind · source) over the
        detail (red for error events)."""
        when = datetime.fromtimestamp(event.ts, UTC).astimezone()
        head = f"{when.strftime('%Y-%m-%d %H:%M:%S')}  ·  {event.kind}  ·  {event.source}"
        item = QListWidgetItem(f"{head} | {event.detail}")
        if event.kind == KIND_ERROR:
            item.setForeground(_ERROR_COLOR)
            item.setData(_ROLE_ERROR, True)
        return item, f"{head} | {event.detail}"

    def _on_event(self, event: LogEvent) -> None:
        """A new log event while the dialog is open: refresh (marshalled onto
        the main thread when the event comes from a worker thread)."""
        self._marshal(self.refresh)

    def _marshal(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when the listener was
        called from a worker thread. The callback is wrapped in a
        ``try/except RuntimeError`` guard at EVERY call site, so a queued
        callback that outlives the dialog (destroyed meanwhile) cannot crash
        the main loop (the ticket-05..10 review lesson)."""
        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("session log dialog callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_closed(self, *_args: Any) -> None:
        """The dialog was closed/destroyed: stop listening to the log
        (idempotent — the GTK original removed its listener on close)."""
        self._capture.remove_listener(self._on_event)


__all__ = [
    "SessionLogDialog",
]
