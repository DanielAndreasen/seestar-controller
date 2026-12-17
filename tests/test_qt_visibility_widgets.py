"""Widget-layer tests for the PySide6 night-timeline view and drift plot
(pyside6-migration ticket 10, porting
:mod:`seestar_controller.visibility.timeline_view` to
:mod:`seestar_controller.qt.visibility_view` and the GTK
``astrometry/view.py`` :class:`DriftPlotView` to
:mod:`seestar_controller.qt.astrometry_view`) — these SKIP when PySide6 is
not installed (headless CI without the ``gui`` extra) via
``pytest.importorskip("PySide6")``, mirroring the gi guard pattern. When
PySide6 IS installed they run headless on the offscreen QPA platform
(``QT_QPA_PLATFORM=offscreen`` from tests/conftest.py); every widget test
requests the session-scoped ``qapp`` fixture (xdist workers crash if a
QWidget is built without a QApplication). No network: the queue entries are
synthetic ``QueueEntry``/``J2000Coord`` objects and the drift plot's project
is a synthetic tmp project with saved WCS rows (reused from
tests/test_astrometry_view.py).

What is asserted when they run: the Qt lazy exports
(``seestar_controller.qt.VisibilityView`` / ``.TimelineCanvas`` /
``.DriftPlotView`` / ``.DriftCanvas``) and the ``build_view("observe")``
wiring (the page carries the timeline + finding-chart + drift sections,
driven by the shared queue / drift controllers); the
:class:`~seestar_controller.qt.visibility_view.VisibilityView` behavior —
the pure ``render_timeline_png`` PNG on the matplotlib
:class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` canvas
(rendered on a worker thread, the busy flag + render key committed when the
work starts, a queue change mid-render re-rendered on completion), the
suggested-order list + the Apply button reordering the queue through the
public ``move`` API, the unset-site placeholder with its Open Settings
button, the empty-queue placeholder, and the PNG export (to mkstemp files);
and the :class:`~seestar_controller.qt.astrometry_view.DriftPlotView`
behavior — the session dropdown, the Refresh button on a worker thread (busy
flag committed when the work starts; store calls marshalled to the pumped Qt
main loop through ``QTimer.singleShot(0, QApplication.instance(), cb)``),
the pure ``render_drift_png`` PNG on the canvas, the placeholder without a
series, and the PNG export. The worker-thread regressions assert a listener
notification from a worker thread renders on the Qt main thread, the
``try/except RuntimeError`` destroyed-widget guard swallows a queued callback
that outlives the widget, and the listeners are removed on destroy.
"""

import datetime
import os
import tempfile
import threading

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from test_astrometry_view import _drift_project, project  # noqa: F401
from test_qt_analysis_widgets import pump, wait_until

from seestar_controller.astrometry import DriftController, DriftError
from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.observing.queue import QueueEntry
from seestar_controller.observing.queue_controller import PlanQueueController
from seestar_controller.qt.astrometry_view import DriftCanvas, DriftPlotView
from seestar_controller.qt.viewer import invoke_on_main
from seestar_controller.qt.visibility_view import TimelineCanvas, VisibilityView
from seestar_controller.ui.state import AppState
from seestar_controller.visibility import VisibilityError, suggest_order

#: The fixed test site settings: Munich (48.1373 N, 11.5755 E, 520 m, Europe/Berlin).
MUNICH_SETTINGS = {
    "site_latitude": "48.1373",
    "site_longitude": "11.5755",
    "site_elevation_m": "520",
    "site_timezone": "Europe/Berlin",
}

#: The fixed test night.
NIGHT = datetime.date(2025, 3, 20)

#: Test targets (J2000).
COORD_M42 = J2000Coord(ra_deg=83.8215, dec_deg=-5.39114)
COORD_RA20 = J2000Coord.from_hours(20.0, 20.0)
COORD_RA5 = J2000Coord.from_hours(5.0, 25.0)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (offscreen via conftest)."""
    return QApplication.instance() or QApplication([])


def _mkstemp(suffix: str) -> str:
    """A fresh temp file path (created + closed; the exports overwrite it)."""
    fd, name = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    return name


def _controller() -> PlanQueueController:
    """A mixed queue: resolved M 42, RA 20h, an unresolved name, RA 5h."""
    qc = PlanQueueController()
    qc.add_resolved("M 42", COORD_M42)
    qc.add_resolved("RA20", COORD_RA20)
    qc.add_entry(QueueEntry(name="Unresolved target"))
    qc.add_resolved("RA5", COORD_RA5)
    return qc


def _view(qc=None, settings=MUNICH_SETTINGS, night=NIGHT, **kwargs) -> VisibilityView:
    kwargs.setdefault("invoke_on_main", invoke_on_main)
    return VisibilityView(
        qc if qc is not None else _controller(),
        settings=settings,
        night=night,
        **kwargs,
    )


# --- wiring -------------------------------------------------------------------


def test_lazy_widget_exports():
    from seestar_controller import qt

    assert qt.VisibilityView is VisibilityView
    assert qt.TimelineCanvas is TimelineCanvas
    assert qt.DriftPlotView is DriftPlotView
    assert qt.DriftCanvas is DriftCanvas


def test_build_view_observe_carries_timeline_and_drift_sections(qapp, tmp_path):
    """``build_view("observe")`` (the app window's factory) wires the ported
    night-timeline view (shared queue controller + the app state's live
    settings + the on_open_settings hook) and the drift plot (shared drift
    controller) as the page's sections — plus, ui-layout ticket 03, the
    finding-chart panel between them (shared queue controller, injected
    star lookup)."""
    from seestar_controller.qt.finding_chart_view import FindingChartView
    from seestar_controller.qt.views import QtObservePage, build_view

    qc = _controller()
    dc = DriftController(invoke_on_main=invoke_on_main)
    state = AppState(tmp_path / "settings.json")
    calls: list[str] = []

    def star_lookup(coord, radius_deg):
        return []

    page = build_view(
        "observe",
        queue_controller=qc,
        drift_controller=dc,
        app_state=state,
        star_lookup=star_lookup,
        on_open_settings=lambda: calls.append("open"),
        invoke_on_main=invoke_on_main,
    )
    try:
        assert isinstance(page, QtObservePage)
        assert page.view_id == "observe"
        assert page.visibility_view.queue_controller is qc
        assert page.visibility_view.settings is not None
        assert page.visibility_view.on_open_settings is not None
        page.visibility_view.on_open_settings()
        assert calls == ["open"]
        assert isinstance(page.finding_chart, FindingChartView)
        assert page.finding_chart.queue_controller is qc
        assert page.finding_chart.star_lookup is star_lookup
        assert page.drift_controller is dc
        assert page.drift_plot.controller is dc
        assert page.sections == (page.visibility_view, page.finding_chart, page.drift_plot)
    finally:
        page.deleteLater()
        pump(qapp)


# --- the night-timeline view ---------------------------------------------------


def test_renders_plot_png_model_and_suggested_order(qapp):
    qc = _controller()
    view = _view(qc)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        # the pure render_timeline_png PNG landed on the matplotlib canvas
        assert view.png_bytes.startswith(PNG_MAGIC)
        assert view.stack.currentWidget() is view.canvas
        assert isinstance(view.canvas, TimelineCanvas)
        assert view.night == NIGHT
        assert view.night_label.text().startswith(f"night of {NIGHT.isoformat()}")
        # the suggested order + the list rows (one per entry, in suggested order)
        model = view.model
        assert model is not None
        assert view.suggested_order() == suggest_order(qc.entries, model.site, NIGHT) == (3, 0, 1, 2)
        labels = tuple(model.labels[i] for i in model.order)
        assert view.suggested_row_labels() == tuple(f"{i + 1}. {label}" for i, label in enumerate(labels))
        # the Apply button is enabled (the queue is not yet in the suggested order)
        assert view.apply_button.isEnabled()
        assert "target(s)" in view.status_label.text()
        assert view.status_label.property("error") is False
    finally:
        view.deleteLater()
        pump(qapp)


def test_renders_with_locations_mapping_and_resolves_the_default(qapp):
    """Multi-location ticket 01: a locations-based settings mapping renders
    through the DEFAULT location (Site.from_settings resolves it); switching
    ``default_location`` and refreshing re-renders at the other site."""
    from seestar_controller.visibility import Site

    settings = {
        "locations": [
            {
                "name": "Home",
                "latitude": "48.1373",
                "longitude": "11.5755",
                "elevation_m": "520",
                "timezone": "Europe/Berlin",
            },
            {
                "name": "Travel",
                "latitude": "-33.8688",
                "longitude": "151.209",
                "elevation_m": "58",
                "timezone": "Australia/Sydney",
            },
        ],
        "default_location": "Home",
    }
    qc = _controller()
    view = _view(qc, settings=lambda: settings)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        model = view.model
        assert model is not None
        assert model.site == Site(48.1373, 11.5755, 520.0, "Europe/Berlin")
        assert view.png_bytes.startswith(PNG_MAGIC)
        # travelling: switch the default and refresh -> the render follows
        settings["default_location"] = "Travel"
        view.refresh()

        def _at_travel_site() -> bool:
            model = view.model
            return (
                not view.busy
                and model is not None
                and model.site == Site(-33.8688, 151.209, 58.0, "Australia/Sydney")
            )

        assert wait_until(qapp, _at_travel_site)
        assert view.png_bytes.startswith(PNG_MAGIC)
        assert view.status_label.property("error") is False
    finally:
        view.deleteLater()
        pump(qapp)


def test_unset_default_location_shows_the_open_settings_placeholder(qapp):
    """A locations list whose default has no coordinates is the unset-site
    case: the actionable placeholder (with the Open Settings button)."""
    settings = {
        "locations": [{"name": "Empty", "latitude": "", "longitude": "", "elevation_m": "", "timezone": ""}],
        "default_location": "Empty",
    }
    calls: list[str] = []
    view = _view(
        PlanQueueController(),
        settings=lambda: settings,
        on_open_settings=lambda: calls.append("open"),
    )
    try:
        assert wait_until(qapp, lambda: not view.busy)
        assert view.model is None
        assert "Set your observing site" in view.placeholder_label.text()
        assert not view.open_settings_button.isHidden()
        view.open_settings_button.click()
        assert calls == ["open"]
    finally:
        view.deleteLater()
        pump(qapp)


def test_apply_button_reorders_the_plan_queue(qapp):
    qc = _controller()
    view = _view(qc)
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        before = tuple(e.name for e in qc.entries)
        view._on_apply_clicked()
        pump(qapp)
        # the queue was reordered through the public move API
        order = (3, 0, 1, 2)
        assert [e.name for e in qc.entries] == [before[i] for i in order]
        # the queue events re-rendered the view: the order is now the identity
        assert wait_until(qapp, lambda: not view.busy and view.suggested_order() == (0, 1, 2, 3))
        assert not view.apply_button.isEnabled()
        # the plot still renders after the apply
        assert view.png_bytes.startswith(PNG_MAGIC)
    finally:
        view.deleteLater()
        pump(qapp)


def test_unset_site_placeholder_offers_open_settings_button(qapp):
    """visibility-planner issue 03: with an ``on_open_settings`` callback the
    unset-site placeholder shows the Open Settings button; without one it
    stays hidden. (``isHidden``, not ``isVisible`` — the top-level widget is
    not shown offscreen.)"""
    calls: list[str] = []
    settings: dict = {}
    view = _view(
        PlanQueueController(),
        settings=lambda: settings,
        on_open_settings=lambda: calls.append("open"),
    )
    try:
        assert wait_until(qapp, lambda: not view.busy)
        assert view.model is None
        assert view.png_bytes == b""
        assert view.stack.currentWidget() is not view.canvas
        assert "Set your observing site" in view.placeholder_label.text()
        assert not view.open_settings_button.isHidden()
        assert not view.apply_button.isEnabled()
        view.open_settings_button.click()
        assert calls == ["open"]
        # once the site is set, the button hides again and the plot renders
        settings.update(MUNICH_SETTINGS)
        qc = view.queue_controller
        qc.add_resolved("M 42", COORD_M42)
        assert wait_until(
            qapp, lambda: not view.busy and view.model is not None and bool(view.png_bytes)
        )
        assert view.open_settings_button.isHidden()
        assert view.stack.currentWidget() is view.canvas
    finally:
        view.deleteLater()
        pump(qapp)


def test_unset_site_without_callback_hides_open_settings_button(qapp):
    view = _view(PlanQueueController(), settings={})
    try:
        assert wait_until(qapp, lambda: not view.busy)
        assert view.on_open_settings is None
        assert view.open_settings_button.isHidden()
        assert "Set your observing site" in view.placeholder_label.text()
    finally:
        view.deleteLater()
        pump(qapp)


def test_empty_queue_placeholder_and_export_error(qapp):
    view = _view(PlanQueueController(), settings=MUNICH_SETTINGS)
    try:
        assert wait_until(qapp, lambda: not view.busy)
        assert view.model is None
        assert "queue is empty" in view.placeholder_label.text()
        assert view.stack.currentWidget() is not view.canvas
        assert view.suggested_row_labels() == ()
        with pytest.raises(VisibilityError):
            view.export_png(_mkstemp(".png"))
    finally:
        view.deleteLater()
        pump(qapp)


def test_export_png_writes_the_rendered_file(qapp):
    view = _view()
    try:
        assert wait_until(qapp, lambda: not view.busy and view.model is not None)
        out = view.export_png(_mkstemp(".png"))
        assert out.read_bytes() == view.png_bytes
        assert out.read_bytes().startswith(PNG_MAGIC)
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
        model = view.model
        assert model is not None and len(model.labels) == 4
        main_ident = threading.main_thread().ident
        refresh_idents: list[int] = []
        original = view.refresh

        def spy():
            refresh_idents.append(threading.get_ident())
            return original()

        view.refresh = spy  # ty: ignore[invalid-assignment]
        worker = threading.Thread(
            target=lambda: qc.add_resolved("RA10", J2000Coord.from_hours(10.0, 40.0)),
            name="queue-worker",
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert wait_until(
            qapp, lambda: not view.busy and view.model is not None and len(view.model.labels) == 5
        )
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
    slowed-down pure ``build_timeline``, ``refresh()`` returns with
    ``busy == True`` immediately, and a queue change arriving mid-render
    marks a re-render that the completion performs (no stale plot)."""
    import time

    import seestar_controller.qt.visibility_view as vis_module

    real_build = vis_module.build_timeline

    def slow_build(*args, **kwargs):
        time.sleep(0.4)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(vis_module, "build_timeline", slow_build)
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
            lambda: not view.busy and view.model is not None and len(view.model.labels) == 5,
            timeout=30.0,
        )
        assert view.png_bytes.startswith(PNG_MAGIC)
        assert view.refresh_button.isEnabled()
    finally:
        view.deleteLater()
        pump(qapp)


def test_marshalled_callback_on_destroyed_widget_is_swallowed(qapp):
    """Destroyed-widget guard (the ticket-05..09 lesson): a callback
    marshalled through ``invoke_on_main`` that outlives the widget raises
    ``RuntimeError`` when it touches the deleted C++ object — the
    ``try/except RuntimeError`` wrapper in :meth:`VisibilityView._marshal`
    swallows it instead of crashing the main loop."""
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


# --- the drift plot -------------------------------------------------------------


@pytest.fixture()
def drift_controller(project):  # noqa: F811  (project fixture from test_astrometry_view)
    """A shared-style drift controller over a tmp project with one session of
    three solved subs (the Qt ``invoke_on_main`` — store calls from the
    view's worker threads are marshalled to the pumped Qt main loop)."""
    sid, _frames = _drift_project(project)
    return DriftController(project=project, invoke_on_main=invoke_on_main), sid


def test_drift_plot_renders_series_and_exports_png(qapp, drift_controller, tmp_path):
    dc, sid = drift_controller
    view = DriftPlotView(dc, invoke_on_main=invoke_on_main)
    try:
        assert wait_until(qapp, lambda: view.session_ids == (sid,))
        assert view.controller is dc
        assert view.drift_controller is dc
        # nothing refreshed yet: the placeholder page is shown
        assert view.stack.currentWidget() is view.placeholder_label
        assert view.png_bytes == b""
        with pytest.raises(DriftError):
            view.export_png(_mkstemp(".png"))
        # Refresh: the series is computed on a worker thread (busy flag
        # committed when the work starts) and rendered to PNG on the canvas
        view.refresh_button.click()
        assert view.busy
        assert not view.refresh_button.isEnabled()
        assert wait_until(
            qapp, lambda: not view.busy and view.series is not None and bool(view.png_bytes)
        )
        assert len(view.series.points) == 3
        assert view.stack.currentWidget() is view.canvas
        assert isinstance(view.canvas, DriftCanvas)
        assert view.png_bytes.startswith(PNG_MAGIC)
        assert "solved frames" in view.status_label.text()
        # export the rendered PNG
        out = view.export_png(_mkstemp(".png"))
        assert out.read_bytes() == view.png_bytes
    finally:
        view.deleteLater()
        pump(qapp)


def test_drift_plot_placeholder_without_project(qapp):
    dc = DriftController(invoke_on_main=invoke_on_main)
    view = DriftPlotView(dc, invoke_on_main=invoke_on_main)
    try:
        pump(qapp)
        assert view.session_ids == ()
        assert view.series is None
        assert view.stack.currentWidget() is view.placeholder_label
        assert "No drift to plot" in view.placeholder_label.text()
        assert view.png_bytes == b""
    finally:
        view.deleteLater()
        pump(qapp)


def test_drift_session_dropdown_selects_on_worker_thread(qapp, project):  # noqa: F811
    from seestar_controller.store import close_session, start_session

    sid1, _ = _drift_project(project)
    close_session(project, sid1)
    sid2 = start_session(project)
    dc = DriftController(project=project, invoke_on_main=invoke_on_main)
    view = DriftPlotView(dc, invoke_on_main=invoke_on_main)
    try:
        assert wait_until(qapp, lambda: set(view.session_ids) == {sid1, sid2})
        # the open/latest session is auto-selected
        assert dc.snapshot.session_id in view.session_ids
        target = sid1 if dc.snapshot.session_id != sid1 else sid2
        view.session_dropdown.setCurrentIndex(view.session_ids.index(target))
        assert view.busy  # committed synchronously when the work starts
        assert wait_until(qapp, lambda: not view.busy and dc.snapshot.session_id == target)
    finally:
        view.deleteLater()
        pump(qapp)


def test_drift_listener_notification_from_worker_thread_renders_on_main(qapp, drift_controller):
    """Worker-thread regression: a listener notification delivered ON A
    WORKER THREAD (a controller whose ``invoke_on_main`` is the default direct
    call) must be marshalled by the view onto the Qt main thread."""
    dc, _sid = drift_controller
    view = DriftPlotView(dc, invoke_on_main=invoke_on_main)
    try:
        main_ident = threading.main_thread().ident
        pump(qapp)
        render_idents: list[int] = []
        original = view._render

        def spy(snapshot):
            render_idents.append(threading.get_ident())
            return original(snapshot)

        view._render = spy  # ty: ignore[invalid-assignment]
        snapshot = dc.snapshot
        worker = threading.Thread(
            target=lambda: view._on_snapshot(snapshot), name="drift-worker"
        )
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert wait_until(qapp, lambda: len(render_idents) >= 1)
        assert set(render_idents) == {main_ident}, (
            f"the render did not land on the main thread (got {render_idents!r})"
        )
    finally:
        view.deleteLater()
        pump(qapp)


def test_drift_marshalled_callback_on_destroyed_widget_is_swallowed(qapp, drift_controller):
    dc, _sid = drift_controller
    view = DriftPlotView(dc, invoke_on_main=invoke_on_main)
    pump(qapp)
    assert view._on_snapshot in dc.listeners
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(qapp)
    assert view._on_snapshot not in dc.listeners  # teardown ran
    ran: list[int] = []

    def touch_destroyed_widget() -> None:
        ran.append(threading.get_ident())
        view.status_label.setText("boom")  # RuntimeError: C++ object deleted

    worker = threading.Thread(target=lambda: view._marshal(touch_destroyed_widget))
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "worker thread stuck"
    assert wait_until(qapp, lambda: bool(ran))
    assert ran == [threading.main_thread().ident]
