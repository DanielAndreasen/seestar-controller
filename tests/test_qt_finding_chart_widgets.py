"""Widget-layer tests for the ui-layout ticket 03 Plan page feature — the
finding-chart panel
(:mod:`seestar_controller.qt.finding_chart_view`, over the pure
:mod:`seestar_controller.observing.finding_chart` core) and the Plan page
wiring (``build_view("observe")`` — the sidebar's "Plan" entry builds the
re-homed Observe page with the queue editor, the night controls, the
session log, the visibility timeline, the finding chart and the drift plot)
— these SKIP when PySide6 is not installed (headless CI without the ``gui``
extra) via ``pytest.importorskip("PySide6")``. When PySide6 IS installed
they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the field-star lookup
is an injected fake (the default is the catalog facade's cached cone search —
the existing resolve/catalog path).

What is asserted when they run: the Qt lazy exports
(``seestar_controller.qt.FindingChartView`` / ``.FindingChartCanvas``); the
``build_view("observe")`` wiring — the page carries the queue editor (shared
queue controller), the night-control buttons (Start/Pause/Skip/Stop/Park +
Session log) and the sections
(visibility timeline, finding chart, drift plot), with the finding chart
driven by the shared queue controller and the injected ``star_lookup``; the
:class:`~seestar_controller.qt.finding_chart_view.FindingChartView` behavior —
the target combo lists only the RESOLVED queue entries, the pure
``render_finding_chart_png`` PNG lands on the matplotlib canvas (rendered on
a worker thread, the busy flag + render key committed when the work starts,
a queue change mid-render re-rendered on completion), the combo switch
re-renders the other target, the empty-queue placeholder, the inline error
when the star lookup fails, the PNG export (to mkstemp files), a queue event
from a worker thread marshalled onto the Qt main thread, the destroyed-widget
``try/except RuntimeError`` guard, and the listener removed on destroy.
"""

import os
import tempfile
import threading

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_qt_analysis_widgets import pump, wait_until

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.catalog.standards import StandardStar
from seestar_controller.observing.queue import QueueEntry
from seestar_controller.observing.queue_controller import PlanQueueController
from seestar_controller.qt.finding_chart_view import (
    EXPORT_PNG_NAME,
    FindingChartCanvas,
    FindingChartView,
)
from seestar_controller.qt.viewer import invoke_on_main

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

COORD_M42 = J2000Coord(ra_deg=83.8215, dec_deg=-5.39114)  # ~ M 42
COORD_M31 = J2000Coord(ra_deg=10.68, dec_deg=41.27)  # ~ M 31


def _star(name, ra_deg, dec_deg, magnitude, distance_deg):
    return StandardStar(
        name=name,
        coord=J2000Coord(ra_deg=ra_deg, dec_deg=dec_deg),
        magnitude=magnitude,
        band="V",
        distance_deg=distance_deg,
    )


def fake_field(coord, radius_deg):
    """A fake star lookup (no network): two stars around the given coord."""
    return [
        _star("HD bright", coord.ra_deg + 0.01, coord.dec_deg - 0.01, 8.1, 0.02),
        _star("HD faint", coord.ra_deg - 0.01, coord.dec_deg + 0.01, 11.5, 0.03),
    ]


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


def _controller() -> PlanQueueController:
    """A mixed queue: resolved M 42, an unresolved name, resolved M 31."""
    qc = PlanQueueController()
    qc.add_resolved("M 42", COORD_M42)
    qc.add_entry(QueueEntry(name="Unresolved target"))
    qc.add_resolved("M 31", COORD_M31)
    return qc


def _view(qc=None, **kwargs) -> FindingChartView:
    kwargs.setdefault("star_lookup", fake_field)
    kwargs.setdefault("invoke_on_main", invoke_on_main)
    return FindingChartView(qc if qc is not None else _controller(), **kwargs)


def _mkstemp(suffix: str) -> str:
    """A fresh temp file path (created + closed; the exports overwrite it)."""
    fd, name = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    return name


# --- wiring -------------------------------------------------------------------


def test_lazy_widget_exports():
    from seestar_controller import qt

    assert qt.FindingChartView is FindingChartView
    assert qt.FindingChartCanvas is FindingChartCanvas


def test_build_view_observe_is_the_plan_page_with_all_sections(qapp, tmp_path):
    """ui-layout ticket 03: the sidebar's "Plan" entry (the pure id
    ``"observe"``) builds the re-homed Observe page — queue editor + night
    controls + session log button on the two-pane view, and the visibility
    timeline, the finding chart and the drift plot as its sections; the
    finding chart is driven by the shared queue controller and the injected
    ``star_lookup`` (the existing resolve/catalog path by default)."""
    from seestar_controller.qt.views import QtObservePage, build_view
    from seestar_controller.ui.state import AppState

    qc = _controller()
    state = AppState(tmp_path / "settings.json")
    page = build_view(
        "observe",
        queue_controller=qc,
        app_state=state,
        star_lookup=fake_field,
        invoke_on_main=invoke_on_main,
    )
    try:
        assert isinstance(page, QtObservePage)
        assert page.view_id == "observe"
        # the old Observe page's widgets all stay under the Plan entry
        assert page.queue_editor.controller is qc
        for button, text in (
            (page.start_button, "Start night"),
            (page.pause_button, "Pause"),
            (page.skip_button, "Skip"),
            (page.stop_button, "Stop"),
            (page.park_button, "Park"),
            (page.log_button, "Session log"),
        ):
            assert button.text() == text
        # the sections: visibility timeline, finding chart, drift plot
        assert page.sections == (
            page.visibility_view,
            page.finding_chart,
            page.drift_plot,
        )
        assert isinstance(page.finding_chart, FindingChartView)
        assert page.finding_chart.queue_controller is qc
        assert page.finding_chart.star_lookup is fake_field
        # the finding chart renders for the first resolved queue target
        assert wait_until(
            qapp, lambda: not page.finding_chart.busy and page.finding_chart.model is not None
        )
        model = page.finding_chart.model
        assert model is not None and model.label == "M 42"
        assert page.finding_chart.png_bytes.startswith(PNG_MAGIC)
    finally:
        page.deleteLater()
        pump(qapp)


# --- the finding-chart view ---------------------------------------------------


def test_renders_png_model_and_target_combo(qapp):
    qc = _controller()
    view = _view(qc)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        # only the RESOLVED entries are combo rows (the unresolved name is not)
        assert view.target_labels() == ("M 42", "M 31")
        assert view.target_combo.currentData() == 0
        # the pure render_finding_chart_png PNG landed on the matplotlib canvas
        assert view.png_bytes.startswith(PNG_MAGIC)
        assert view.stack.currentWidget() is view.canvas
        assert isinstance(view.canvas, FindingChartCanvas)
        model = view.model
        assert model is not None
        assert model.label == "M 42"
        assert model.coord == COORD_M42
        assert [s.name for s in model.stars] == ["HD bright", "HD faint"]
        assert "M 42" in view.status_label.text()
        assert "2 field star(s)" in view.status_label.text()
        assert view.status_label.property("error") is False
        assert view.refresh_button.isEnabled()
    finally:
        view.deleteLater()
        pump(qapp)


def test_combo_switch_rerenders_the_other_target(qapp):
    qc = _controller()
    view = _view(qc)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        assert view.model is not None and view.model.label == "M 42"
        view.target_combo.setCurrentIndex(1)  # -> M 31
        assert wait_until(
            qapp,
            lambda: not view.busy and view.model is not None and view.model.label == "M 31",
        )
        assert view.current_target() == (2, qc.entries[2])
        assert "M 31" in view.status_label.text()
    finally:
        view.deleteLater()
        pump(qapp)


def test_queue_change_updates_combo_and_rerenders(qapp):
    qc = PlanQueueController()
    qc.add_resolved("M 42", COORD_M42)
    view = _view(qc)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        assert view.target_labels() == ("M 42",)
        # add an unresolved name -> no new combo row; add a resolved one -> row
        qc.add_entry(QueueEntry(name="Unresolved target"))
        pump(qapp)
        assert view.target_labels() == ("M 42",)
        qc.add_resolved("M 31", COORD_M31)
        assert wait_until(qapp, lambda: view.target_labels() == ("M 42", "M 31"))
        # the selection (M 42) survives the rebuild
        assert view.target_combo.currentData() == 0
        assert wait_until(
            qapp, lambda: not view.busy and view.model is not None and view.model.label == "M 42"
        )
        # removing every resolved target -> the empty placeholder
        qc.clear()
        assert wait_until(qapp, lambda: not view.busy and view.model is None)
        assert view.stack.currentWidget() is view.stack.widget(0)
        assert "No resolved targets" in view.placeholder_label.text()
        assert view.png_bytes == b""
    finally:
        view.deleteLater()
        pump(qapp)


def test_star_lookup_failure_is_an_inline_error(qapp):
    def boom(coord, radius_deg):
        raise RuntimeError("catalog down")

    qc = _controller()
    view = _view(qc, star_lookup=boom)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is None)
        assert view.stack.currentWidget() is view.stack.widget(0)
        assert "unavailable" in view.placeholder_label.text().lower()
        assert "catalog down" in view.status_label.text()
        assert view.status_label.property("error") is True
    finally:
        view.deleteLater()
        pump(qapp)


def test_export_png_writes_the_rendered_file(qapp):
    qc = _controller()
    view = _view(qc)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        out = _mkstemp(".png")
        try:
            path = view.export_png(out)
            assert path.read_bytes() == view.png_bytes
            assert view.png_bytes.startswith(PNG_MAGIC)
        finally:
            os.unlink(out)
        # nothing rendered yet -> FindingChartError
        from seestar_controller.observing.finding_chart import FindingChartError

        view._model = None
        view._png_bytes = b""
        with pytest.raises(FindingChartError, match="nothing to export"):
            view.export_png(_mkstemp(".png"))
        assert EXPORT_PNG_NAME == "finding-chart.png"
    finally:
        view.deleteLater()
        pump(qapp)


def test_queue_event_from_worker_thread_rerenders_on_main(qapp):
    """Worker-thread regression: a queue-changed event delivered ON A WORKER
    THREAD must be marshalled onto the Qt main thread through the injected
    ``invoke_on_main`` (a zero-timer WITH the QApplication as context
    object) and re-render there."""
    qc = _controller()
    view = _view(qc)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        main_ident = threading.main_thread().ident
        refresh_idents: list[int] = []
        original = view.refresh

        def spy():
            refresh_idents.append(threading.get_ident())
            return original()

        view.refresh = spy
        worker = threading.Thread(
            target=lambda: qc.add_resolved("RA10", J2000Coord.from_hours(10.0, 40.0)),
            name="queue-worker",
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert wait_until(qapp, lambda: view.target_labels() == ("M 42", "M 31", "RA10"))
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        assert refresh_idents and set(refresh_idents) == {main_ident}, (
            f"the queue-event refresh did not land on the main thread ({refresh_idents!r})"
        )
    finally:
        view.deleteLater()
        pump(qapp)


def test_busy_flag_committed_when_render_starts_and_rerender_after_mid_render_change(
    qapp, monkeypatch
):
    """The busy flag + render key are committed when the work starts: with a
    slowed-down pure ``build_finding_chart``, ``refresh()`` returns with
    ``busy == True`` immediately, and a queue change arriving mid-render
    marks a re-render that the completion performs (no stale plot)."""
    import time

    import seestar_controller.qt.finding_chart_view as fc_module

    real_build = fc_module.build_finding_chart

    def slow_build(*args, **kwargs):
        time.sleep(0.4)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(fc_module, "build_finding_chart", slow_build)
    qc = _controller()
    view = _view(qc)
    try:
        # wait out the constructor's render, then slow-render again
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        view.refresh()
        assert view.busy  # committed synchronously, before the worker finishes
        assert not view.refresh_button.isEnabled()
        # a queue change arrives while the render is in flight
        qc.add_resolved("RA10", J2000Coord.from_hours(10.0, 40.0))
        assert wait_until(
            qapp,
            lambda: not view.busy
            and view.model is not None
            and view.target_labels() == ("M 42", "M 31", "RA10"),
            timeout=30.0,
        )
        assert view.png_bytes.startswith(PNG_MAGIC)
        assert view.refresh_button.isEnabled()
    finally:
        view.deleteLater()
        pump(qapp)


def test_marshalled_callback_on_destroyed_widget_is_swallowed(qapp):
    """Destroyed-widget guard: a callback marshalled through
    ``invoke_on_main`` that outlives the widget raises ``RuntimeError`` when it
    touches the deleted C++ object — the ``try/except RuntimeError`` wrapper
    in :meth:`FindingChartView._marshal` swallows it instead of crashing the
    main loop."""
    qc = _controller()
    view = _view(qc)
    assert wait_until(qapp, lambda: not view.busy and view.model is not None)
    assert view._on_queue_event in qc.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert view._on_queue_event not in qc.listeners  # teardown ran
    ran: list[int] = []

    def touch_destroyed_widget() -> None:
        ran.append(threading.get_ident())
        view.status_label.setText("boom")  # RuntimeError: C++ object deleted

    worker = threading.Thread(target=lambda: view._marshal(touch_destroyed_widget))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    # the queued callback ran on the main thread and its RuntimeError was
    # swallowed by the guard (the test would have crashed otherwise)
    assert wait_until(qapp, lambda: bool(ran))
    assert ran == [threading.main_thread().ident]


def test_listener_removed_on_destroy(qapp):
    qc = _controller()
    view = _view(qc)
    assert wait_until(qapp, lambda: not view.busy)
    assert view._on_queue_event in qc.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert view._on_queue_event not in qc.listeners
