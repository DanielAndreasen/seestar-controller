"""Widget-layer tests for the PySide6 session-report panel and session-log
dialog (pyside6-migration ticket 10, porting
:mod:`seestar_controller.observing.report_panel` to
:mod:`seestar_controller.qt.report_panel` and
:mod:`seestar_controller.observing.session_log_dialog` to
:mod:`seestar_controller.qt.session_log_dialog`) — these SKIP when PySide6
is not installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the project is a
synthetic tmp project with one closed session (one sub-frame +
measurement), and the ``open_uri`` is an injected recorder.

What is asserted when they run: the Qt lazy exports
(``seestar_controller.qt.SessionReportPanel`` / ``.SessionLogDialog``) and
the Observe view's Session log button opening the ported dialog; the
:class:`~seestar_controller.qt.report_panel.SessionReportPanel` behavior —
**Generate report** runs the pure
:func:`~seestar_controller.report.generate_report` on a worker thread
against a FRESH store connection (``open_project(path, fresh=True)`` — never
the main-thread-bound handle), the busy flag is committed when the work
starts and the buttons disable, the result is marshalled back through the
injected ``invoke_on_main`` (a zero-timer WITH the ``QApplication`` as
context object) with the ``try/except RuntimeError`` destroyed-widget guard
in :meth:`_marshal`, the HTML is saved into the project, listed in the
saved-reports list and opened via the injected ``open_uri``; **Export PDF**
does the same with :func:`~seestar_controller.report.generate_pdf`; a failure
(unknown session) lands on the status line with the ``error`` property —
never a crash; and the
:class:`~seestar_controller.qt.session_log_dialog.SessionLogDialog` lists the
capture's events (oldest first, error rows marked) with the frames summary,
embeds the report panel, refreshes on new log events while open (marshalled
onto the Qt main thread when the event comes from a worker thread), and
removes its listener on close/destroy.
"""

import io
import threading

import pytest

pytest.importorskip("PySide6")

import numpy as np
from astropy.io import fits as pyfits
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication
from test_qt_analysis_widgets import pump, wait_until
from test_qt_observe_widgets import (  # noqa: F401  (fixtures)
    controller,
    observe_stub,
    observe_view,
)

from seestar_controller.observing.capture import KIND_ERROR, KIND_GOTO, SessionCapture
from seestar_controller.qt.report_panel import SessionReportPanel
from seestar_controller.qt.session_log_dialog import SessionLogDialog
from seestar_controller.qt.viewer import invoke_on_main
from seestar_controller.store import (
    KIND_SUB,
    add_measurement,
    close_session,
    create_project,
    start_session,
    store_frame,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def project_session(tmp_path):
    """A real (pure) project with one closed session: one sub-frame +
    measurement (no network)."""
    project = create_project("Report Night", root=tmp_path / "projects")
    sid = start_session(project)
    hdu = pyfits.PrimaryHDU(data=np.zeros((4, 4), dtype=np.float32))
    hdu.header["DATE-OBS"] = "2026-11-20T22:00:00.000"
    buf = io.BytesIO()
    pyfits.HDUList([hdu]).writeto(buf)
    frame = store_frame(project, sid, KIND_SUB, buf.getvalue())
    add_measurement(project, frame.id, 12.5, jd=2460000.5, mag_err=0.02)
    close_session(project, sid)
    yield project, sid
    project.close()


@pytest.fixture()
def capture(project_session):
    """A real pure SessionCapture over the tmp project's session (device is a
    duck-typed double — the dialog only reads the log/project)."""
    project, sid = project_session
    return SessionCapture(object(), project, sid)


def make_panel(project, sid, opened, **kwargs):
    kwargs.setdefault("invoke_on_main", invoke_on_main)
    return SessionReportPanel(project, sid, open_uri=opened.append, **kwargs)


# --- wiring -------------------------------------------------------------------


def test_lazy_widget_exports():
    from seestar_controller import qt

    assert qt.SessionReportPanel is SessionReportPanel
    assert qt.SessionLogDialog is SessionLogDialog


def test_observe_view_log_button_opens_the_ported_dialog(
    qapp, project_session, observe_stub, observe_view  # noqa: F811
):
    """The Observe view's Session log button opens the ported
    :class:`SessionLogDialog` for the controller's capture."""
    project, sid = project_session
    observe_stub.capture = SessionCapture(object(), project, sid)
    try:
        observe_view.log_button.click()
        pump(qapp)
        dialog = observe_view.log_dialog
        assert isinstance(dialog, SessionLogDialog)
        assert dialog.capture is observe_stub.capture
        assert dialog.report_panel.project is project
        assert dialog.report_panel.session_id == sid
        dialog.reject()
        pump(qapp)
        assert observe_view.log_dialog is None
    finally:
        observe_view.deleteLater()
        pump(qapp)


# --- the session report panel ---------------------------------------------------


def test_panel_layout_and_initially_empty_reports(qapp, project_session):
    project, sid = project_session
    opened: list = []
    panel = make_panel(project, sid, opened)
    try:
        assert panel.project is project
        assert panel.session_id == sid
        assert panel.generate_button.text() == "Generate report"
        assert panel.pdf_button.text() == "Export PDF"
        assert panel.generate_button.isEnabled()
        assert panel.pdf_button.isEnabled()
        assert panel.report_row_count() == 0
        assert not panel.busy
    finally:
        panel.deleteLater()
        pump(qapp)


def test_generate_button_saves_opens_and_lists_the_html(qapp, project_session):
    project, sid = project_session
    opened: list = []
    panel = make_panel(project, sid, opened)
    try:
        panel.generate_button.click()
        # the busy flag is committed when the work starts; one worker at a
        # time (the buttons disable)
        assert panel.busy
        assert not panel.generate_button.isEnabled()
        assert not panel.pdf_button.isEnabled()
        assert "generating" in panel.status_label.text()
        assert wait_until(qapp, lambda: not panel.busy and panel.report_row_count() == 1)
        assert panel.generate_button.isEnabled()
        assert len(opened) == 1 and opened[0].name.endswith(".html")
        assert opened[0].parent == project.path / "reports"
        assert b"<html" in opened[0].read_bytes()[:4096].lower()
        assert "saved" in panel.status_label.text()
        assert panel.status_label.property("error") is False
        assert ".html" in panel.report_row_label(0)
        assert panel.report_row_path(0) == opened[0]
    finally:
        panel.deleteLater()
        pump(qapp)


def test_pdf_button_saves_and_lists_the_pdf(qapp, project_session):
    project, sid = project_session
    opened: list = []
    panel = make_panel(project, sid, opened)
    try:
        panel.pdf_button.click()
        assert wait_until(qapp, lambda: not panel.busy and panel.report_row_count() == 1)
        assert opened[0].name.endswith(".pdf")
        assert opened[0].read_bytes().startswith(b"%PDF")
        assert ".pdf" in panel.report_row_label(0)
    finally:
        panel.deleteLater()
        pump(qapp)


def test_generate_failure_lands_on_the_status_line(qapp, project_session):
    project, _sid = project_session
    opened: list = []
    panel = make_panel(project, "no-such-session", opened)
    try:
        panel.generate_button.click()
        assert wait_until(qapp, lambda: not panel.busy)
        assert panel.status_label.property("error") is True
        assert "no-such-session" in panel.status_label.text()
        assert opened == []
        assert panel.report_row_count() == 0
        assert panel.generate_button.isEnabled()  # re-enabled after the failure
    finally:
        panel.deleteLater()
        pump(qapp)


def test_report_row_activation_opens_the_file(qapp, project_session):
    project, sid = project_session
    opened: list = []
    panel = make_panel(project, sid, opened)
    try:
        panel.generate_button.click()
        assert wait_until(qapp, lambda: not panel.busy and panel.report_row_count() == 1)
        opened.clear()
        item = panel.reports_list.item(0)
        panel.reports_list.itemActivated.emit(item)
        assert opened == [panel.report_row_path(0)]
    finally:
        panel.deleteLater()
        pump(qapp)


def test_panel_marshalled_callback_on_destroyed_widget_is_swallowed(qapp, project_session):
    """Destroyed-widget guard (the ticket-05..10 lesson): a worker
    completion marshalled through ``invoke_on_main`` that outlives the panel
    raises ``RuntimeError`` when it touches the deleted C++ object — the
    ``try/except RuntimeError`` wrapper in :meth:`SessionReportPanel._marshal`
    swallows it instead of crashing the main loop."""
    project, sid = project_session
    panel = make_panel(project, sid, [])
    pump(qapp)
    panel.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    ran: list[int] = []

    def touch_destroyed_widget() -> None:
        ran.append(threading.get_ident())
        panel.status_label.setText("boom")  # RuntimeError: C++ object deleted

    worker = threading.Thread(target=lambda: panel._marshal(touch_destroyed_widget))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    assert wait_until(qapp, lambda: bool(ran))
    assert ran == [threading.main_thread().ident]


# --- the session log dialog -----------------------------------------------------


def test_dialog_lists_events_summary_and_embeds_report_panel(qapp, capture, project_session):
    project, sid = project_session
    capture.log.append(KIND_GOTO, "goto RA 5.5000h Dec -5.0000°", source="executor", state="slewing")
    capture.log.append(KIND_ERROR, "error on entry 0: RpcError: boom", source="executor")
    dialog = SessionLogDialog(capture, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert dialog.capture is capture
        assert dialog.windowTitle() == f"Session log — {sid}"
        assert dialog.row_count() == len(capture.events()) == 2
        assert "goto" in dialog.row_label(0) and "goto RA 5.5000h" in dialog.row_label(0)
        assert "error" in dialog.row_label(1) and "RpcError: boom" in dialog.row_label(1)
        # the error row is marked
        assert dialog.rows()[1].data(int(Qt.ItemDataRole.UserRole)) is True
        assert "session" in dialog.summary_label.text() and sid in dialog.summary_label.text()
        assert "1 frame(s) stored (1 sub, 0 stack)" in dialog.summary_label.text()
        # the embedded report panel is wired to the capture's project/session
        assert isinstance(dialog.report_panel, SessionReportPanel)
        assert dialog.report_panel.project is project
        assert dialog.report_panel.session_id == sid
        # the dialog listens to the log while open
        assert dialog._on_event in capture.listeners
    finally:
        dialog.reject()
        pump(qapp)


def test_dialog_refreshes_on_new_event_from_a_worker_thread(qapp, capture):
    """A log event appended ON A WORKER THREAD while the dialog is open must
    be marshalled onto the Qt main thread through the injected
    ``invoke_on_main`` and refresh the dialog there."""
    dialog = SessionLogDialog(capture, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert dialog.row_count() == 0
        main_ident = threading.main_thread().ident
        refresh_idents: list[int] = []
        original = dialog.refresh

        def spy():
            refresh_idents.append(threading.get_ident())
            return original()

        dialog.refresh = spy  # ty: ignore[invalid-assignment]
        worker = threading.Thread(
            target=lambda: capture.log.append(KIND_GOTO, "goto RA 10.0000h Dec +20.0000°", source="executor"),
            name="log-worker",
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert wait_until(qapp, lambda: dialog.row_count() == 1)
        assert refresh_idents and set(refresh_idents) == {main_ident}, (
            f"the event refresh did not land on the main thread ({refresh_idents!r})"
        )
        assert "goto RA 10.0000h" in dialog.row_label(0)
    finally:
        dialog.reject()
        pump(qapp)


def test_dialog_removes_listener_on_close_and_destroy(qapp, capture):
    dialog = SessionLogDialog(capture, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert dialog._on_event in capture.listeners
    dialog.reject()  # finished -> _on_closed
    pump(qapp)
    assert dialog._on_event not in capture.listeners
    # and the destroyed backstop is idempotent
    dialog2 = SessionLogDialog(capture, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert dialog2._on_event in capture.listeners
    dialog2.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert dialog2._on_event not in capture.listeners


def test_dialog_marshalled_callback_on_destroyed_widget_is_swallowed(qapp, capture):
    dialog = SessionLogDialog(capture, invoke_on_main=invoke_on_main)
    pump(qapp)
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert dialog._on_event not in capture.listeners
    ran: list[int] = []

    def touch_destroyed_widget() -> None:
        ran.append(threading.get_ident())
        dialog.summary_label.setText("boom")  # RuntimeError: C++ object deleted

    worker = threading.Thread(target=lambda: dialog._marshal(touch_destroyed_widget))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    assert wait_until(qapp, lambda: bool(ran))
    assert ran == [threading.main_thread().ident]
