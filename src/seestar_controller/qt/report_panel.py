"""The session report panel — the PySide6 port of
:mod:`seestar_controller.observing.report_panel` (pyside6-migration
ticket 10).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.observing.capture` / :mod:`seestar_controller.report`
/ :mod:`seestar_controller.store`) or eagerly by the package ``__init__`` —
the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterpart of the GTK :class:`~seestar_controller.observing.report_panel.SessionReportPanel`:
the per-session report action area embedded in the
:class:`~seestar_controller.qt.session_log_dialog.SessionLogDialog` — a
**Generate report** button and an **Export PDF** button over a status line and
a "saved reports" :class:`QListWidget`.

- **Generate report** runs :func:`~seestar_controller.report.generate_report`
  on a WORKER thread (the report renders matplotlib plots — it must never
  block the main thread); the worker does NOT use the panel's ``project``
  handle directly — its sqlite connection was created on the main thread
  (``check_same_thread`` default) and may not be used from another thread, so
  the worker RE-OPENS the project on its own thread
  (:func:`~seestar_controller.store.open_project` with ``fresh=True``; the db
  runs in WAL mode, so a second connection is a safe concurrent reader) and
  runs the whole report against that fresh connection. The result is
  marshalled back onto the Qt main thread through the injected
  ``invoke_on_main`` (a zero-timer WITH the ``QApplication`` as context
  object, :func:`seestar_controller.qt.viewer.invoke_on_main`) with the
  ``try/except RuntimeError`` destroyed-widget guard in :meth:`_marshal`, the
  report is saved into the project (``reports/<session_id>.html``), the
  saved-reports list refreshes, and the HTML is opened with
  :class:`QDesktopServices` (injectable ``open_uri`` for tests);
- **Export PDF** does the same with
  :func:`~seestar_controller.report.generate_pdf` (``reports/<session_id>.pdf``);
- the **saved reports** list shows every ``reports/<session_id>.*`` file
  (:func:`~seestar_controller.report.list_session_reports`); activating a row
  opens that file;
- failures (unknown session, store error, write error) land on the status
  line — never a crash; while a report is being generated the buttons are
  disabled (one worker at a time; the busy flag is committed when the work
  starts).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.report import (
    generate_pdf,
    generate_report,
    list_session_reports,
)
from seestar_controller.store.project import open_project

from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: Type of the injectable "open a file with the system handler" callable.
OpenUri = Callable[[Path], None]

#: Item-data role carrying the report file path on a saved-reports row.
_ROLE_PATH = int(Qt.ItemDataRole.UserRole)

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def _open_with_system_handler(path: Path) -> None:
    """The default ``open_uri``: open ``path`` with the system handler via
    :meth:`QDesktopServices.openUrl` (the Qt counterpart of ``Gtk.show_uri``)."""
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve())))


class SessionReportPanel(QWidget):
    """The per-session report actions: Generate report / Export PDF buttons,
    a status line, and the list of saved reports of the session.

    - ``project`` — the open store project the reports are saved into;
    - ``session_id`` — the session the report is generated for;
    - ``open_uri`` — how a generated/saved report is opened (default:
      :class:`QDesktopServices` via :func:`_open_with_system_handler`; tests
      inject a recorder);
    - ``invoke_on_main`` — marshals the worker result onto the Qt main thread
      (default: :func:`seestar_controller.qt.viewer.invoke_on_main` — a
      zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        project: Any,
        session_id: str,
        *,
        open_uri: OpenUri | None = None,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._project = project
        self._session_id = session_id
        self._open_uri: OpenUri = open_uri if open_uri is not None else _open_with_system_handler
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._busy = False
        self._worker: threading.Thread | None = None
        self._report_paths: list[Path] = []

        group = QGroupBox("Session report")
        group_layout = QVBoxLayout(group)

        buttons = QHBoxLayout()
        self._generate_button = QPushButton("Generate report")
        self._generate_button.setToolTip(
            "Generate the HTML report of this session into the project and open it"
        )
        self._generate_button.clicked.connect(lambda _c=False: self._on_generate_clicked())
        self._pdf_button = QPushButton("Export PDF")
        self._pdf_button.setToolTip(
            "Export the same report as a PDF next to the HTML and open it"
        )
        self._pdf_button.clicked.connect(lambda _c=False: self._on_pdf_clicked())
        buttons.addWidget(self._generate_button)
        buttons.addWidget(self._pdf_button)
        buttons.addStretch(1)
        group_layout.addLayout(buttons)

        self._status_label = QLabel("")
        self._status_label.setStyleSheet("color: #9a9996;")
        self._status_label.setWordWrap(True)
        group_layout.addWidget(self._status_label)

        self._reports_list = QListWidget()
        self._reports_list.setMaximumHeight(120)
        self._reports_list.itemActivated.connect(self._on_report_row_activated)
        group_layout.addWidget(self._reports_list)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(group)

        self.refresh_reports()

    # -- public helpers (also used by the widget tests) ------------------------

    @property
    def project(self) -> Any:
        """The project the reports are saved into."""
        return self._project

    @property
    def session_id(self) -> str:
        """The session the report is generated for."""
        return self._session_id

    @property
    def generate_button(self) -> QPushButton:
        """The 'Generate report' button."""
        return self._generate_button

    @property
    def pdf_button(self) -> QPushButton:
        """The 'Export PDF' button."""
        return self._pdf_button

    @property
    def status_label(self) -> QLabel:
        """The status line (progress / saved path / error)."""
        return self._status_label

    @property
    def reports_list(self) -> QListWidget:
        """The saved-reports list."""
        return self._reports_list

    @property
    def busy(self) -> bool:
        """True while a report generation runs on the worker thread (committed
        when the work starts, in :meth:`_run_worker`)."""
        return self._busy

    def report_row_count(self) -> int:
        """The number of listed saved reports."""
        return self._reports_list.count()

    def report_row_label(self, index: int) -> str:
        """The label of saved-report row ``index``."""
        item = self._reports_list.item(index)
        return item.text() if item is not None else ""

    def report_row_path(self, index: int) -> Path:
        """The file path of saved-report row ``index``."""
        return self._report_paths[index]

    def refresh_reports(self) -> None:
        """Rebuild the saved-reports list from the project's ``reports/``
        directory (best-effort — a store problem must not break the panel)."""
        self._reports_list.clear()
        self._report_paths = []
        try:
            reports = list_session_reports(self._project, self._session_id)
        except Exception:
            logger.debug("could not list the saved reports", exc_info=True)
            reports = ()
        for path in reports:
            item = QListWidgetItem(f"{path.name}  ({path.stat().st_size} bytes)")
            item.setData(_ROLE_PATH, str(path))
            self._reports_list.addItem(item)
            self._report_paths.append(path)

    # -- button handlers ---------------------------------------------------------

    def _on_generate_clicked(self) -> None:
        """Generate report: run ``generate_report`` on a worker thread."""
        self._run_worker("HTML report", generate_report)

    def _on_pdf_clicked(self) -> None:
        """Export PDF: run ``generate_pdf`` on a worker thread."""
        self._run_worker("PDF report", generate_pdf)

    def _run_worker(self, what: str, func: Callable[[Any, str], Path]) -> None:
        """Run ``func(project, session_id)`` on a daemon worker thread (the
        report rendering must never block the main thread); the outcome is
        marshalled back with ``invoke_on_main`` (a zero-timer WITH the
        ``QApplication`` as context object). One worker at a time — the busy
        flag is committed HERE, when the work starts, and a second click
        while busy is ignored.

        The worker runs ``func`` against a FRESH store connection opened on
        its own thread (:meth:`_run_with_worker_store`) — never against
        ``self._project``, whose db connection is main-thread-bound."""
        if self._busy:
            return
        self._busy = True
        self._set_buttons_enabled(False)
        self._set_status(f"generating {what}…", error=False)

        def work() -> None:
            try:
                path = self._run_with_worker_store(func)
            except Exception as exc:  # noqa: BLE001 - surfaced on the status line
                outcome: tuple[bool, Path | None, Exception | None] = (False, None, exc)
            else:
                outcome = (True, path, None)
            self._marshal(lambda: self._on_worker_done(what, outcome))

        self._worker = threading.Thread(
            target=work, name="seestar-qt-session-report", daemon=True
        )
        self._worker.start()

    def _run_with_worker_store(self, func: Callable[[Any, str], Path]) -> Path:
        """Run ``func(project, session_id)`` on the CALLING (worker) thread
        against a fresh store connection opened on that thread, and return
        its result.

        ``self._project`` was opened on the main thread and its sqlite
        connection is bound to that thread (``sqlite3.connect`` default
        ``check_same_thread=True``) — a store read from the worker through
        it raises ``sqlite3.ProgrammingError``. So the project directory is
        re-opened here with :func:`~seestar_controller.store.open_project`
        (``fresh=True`` — since issue 08 a plain re-open of an open path
        returns the existing main-thread handle, which stays thread-bound):
        the fresh handle gets its own db connection created on this worker
        thread, the db runs in WAL mode, so it is a safe concurrent reader,
        and the whole report (data collection, plot rendering, atomic file
        write) runs on the worker against it — every sqlite object is used
        only on the thread that created it and the main thread stays free.
        The fresh connection is closed when done.

        A project handle without a ``path`` (not a real store project) is
        passed through unchanged — ``func`` applies its own contract.
        """
        project_path = getattr(self._project, "path", None)
        if project_path is None:
            return func(self._project, self._session_id)
        with open_project(project_path, fresh=True) as worker_project:
            return func(worker_project, self._session_id)

    def _on_worker_done(self, what: str, outcome: tuple[bool, Path | None, Exception | None]) -> None:
        """The worker finished (runs on the main thread via ``invoke_on_main``):
        show the result, refresh the saved-reports list, open the report."""
        ok, path, exc = outcome
        self._busy = False
        self._set_buttons_enabled(True)
        if ok and path is not None:
            self._set_status(f"saved {path.name}", error=False)
            self.refresh_reports()
            try:
                self._open_uri(path)
            except Exception:
                logger.debug("could not open %s", path, exc_info=True)
                self._set_status(f"saved {path.name} (could not open it)", error=False)
        else:
            assert exc is not None
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)

    def _on_report_row_activated(self, item: QListWidgetItem) -> None:
        """A saved-report row was activated: open that file."""
        raw = item.data(_ROLE_PATH)
        if raw is None:
            return
        try:
            self._open_uri(Path(raw))
        except Exception:
            logger.debug("could not open the saved report", exc_info=True)
            self._set_status("could not open the saved report", error=True)

    # -- internals ---------------------------------------------------------------

    def _marshal(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when called from the
        worker thread. The callback is wrapped in a ``try/except RuntimeError``
        guard at EVERY call site, so a queued callback that outlives the
        widget (destroyed meanwhile) cannot crash the main loop (the
        ticket-05..10 review lesson)."""
        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("report panel callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _set_buttons_enabled(self, enabled: bool) -> None:
        self._generate_button.setEnabled(enabled)
        self._pdf_button.setEnabled(enabled)

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "OpenUri",
    "SessionReportPanel",
]
