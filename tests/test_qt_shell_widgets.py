"""Widget-layer tests for the PySide6 app shell (pyside6-migration ticket
01) — these SKIP when PySide6 is not installed (headless CI without the
`gui` extra) via ``pytest.importorskip("PySide6")``, mirroring the gi guard
pattern of tests/test_ui_widgets.py. When PySide6 IS installed they run
headless on the offscreen QPA platform (``QT_QPA_PLATFORM=offscreen`` is set
in tests/conftest.py before any PySide6 import — no display needed).

What is asserted when they run: the main window has one sidebar row + one
stack page per pure-layer view, sidebar selection switches the stack page
and updates the pure :class:`~seestar_controller.ui.state.AppState`, the
Observe page is the ported PySide6 Observe view wired to the app's shared
controllers, the App > Settings… action opens the settings dialog bound to
the shared pure SettingsController (live validation gates Save, save()
persists), the toast area is fed by the pure NotificationBus through the
NotificationToasts presenter (severity-based timeouts, main-thread
marshalling, detach stops), build_view returns the real page for every
registry id (ui-layout ticket 01 added the new stacking/movers ids as
placeholders; ticket 02 gave status its real Status page, ticket 04 gave
stacking its real Image ▸ Stacking page, ticket 07 gave movers its real
Science ▸ Astrometry page hosting the Movers overlay) and raises
UnknownViewError
for unknown ids, the sidebar renders the
grouped ui-layout registry with non-selectable Image/Science headers, and
apply_dark_theme drives Qt's color scheme.
"""

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from seestar_controller.ui.notifications import (
    Notification,
    NotificationSeverity,
)
from seestar_controller.ui.state import (
    DEFAULT_VIEW_ID,
    EDITABLE_SETTINGS_KEYS,
    UnknownViewError,
)


@pytest.fixture(scope="session")
def qapp():
    """One QApplication for the whole session (Qt allows only one), offscreen
    via QT_QPA_PLATFORM=offscreen from conftest."""
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def qt_app(qapp, tmp_path):
    """A SeestarQtApplication with its settings file in tmp_path.

    Qt allows a single QApplication per process, so the application object
    is the session-scoped ``qapp`` — the per-test isolation comes from the
    fresh settings path + a fresh window. The shared controllers are rebuilt
    per test by constructing a lightweight namespace mirroring
    SeestarQtApplication's attributes.
    """
    from types import SimpleNamespace

    from seestar_controller.astrometry import SolveController
    from seestar_controller.enhance import EditorController, ViewerController
    from seestar_controller.gaia import CrossmatchController
    from seestar_controller.observing.observe_controller import ObserveController
    from seestar_controller.observing.queue_controller import PlanQueueController
    from seestar_controller.qt.app import invoke_on_main
    from seestar_controller.ui.connection import ConnectionController
    from seestar_controller.ui.notifications import (
        NotificationBus,
        NotificationController,
    )
    from seestar_controller.ui.settings import SettingsController
    from seestar_controller.ui.state import AppState

    state = AppState(tmp_path / "settings.json")
    settings = SettingsController(state)
    connection = ConnectionController(settings, invoke_on_main=invoke_on_main)
    bus = NotificationBus()
    notifications = NotificationController(bus, connection, invoke_on_main=invoke_on_main)
    queue_controller = PlanQueueController()
    observe_controller = ObserveController(
        connection, queue_controller, bus, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 03: the shared enhance-page controllers
    viewer_controller = ViewerController()
    editor_controller = EditorController(viewer_controller, invoke_on_main=invoke_on_main)
    crossmatch_controller = CrossmatchController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    solve_controller = SolveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 04: the shared photometry-page controllers
    from seestar_controller.photometry import (
        PickController,
        RunController,
        SuggestionController,
    )

    picker_controller = PickController(viewer_controller=viewer_controller)
    suggest_controller = SuggestionController(picker_controller=picker_controller)
    run_controller = RunController(
        picker_controller=picker_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 06: the shared analysis-page controllers
    from seestar_controller.analysis import LightcurveController, PeriodController

    lightcurve_controller = LightcurveController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    period_controller = PeriodController(
        lightcurve_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 07: the shared quality controller (the
    # Lightcurve page's session-quality section follows the viewer controller)
    from seestar_controller.frame_quality import QualityController

    quality_controller = QualityController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 08: the shared overlay controllers (the
    # Photometry page's Movers / Variables tabs follow the viewer controller)
    from seestar_controller.moving_objects import MoverController
    from seestar_controller.variable_scan import ScanController

    mover_controller = MoverController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    scan_controller = ScanController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 09: the shared H-R diagram controller (the
    # H-R diagram page follows the viewer controller)
    from seestar_controller.hr_diagram import HrDiagramController

    hr_diagram_controller = HrDiagramController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    # pyside6-migration ticket 10: the shared drift controller (the Observe
    # page's drift plot follows the viewer controller)
    from seestar_controller.astrometry import DriftController

    drift_controller = DriftController(
        viewer_controller=viewer_controller, invoke_on_main=invoke_on_main
    )
    return SimpleNamespace(
        qt_app=qapp,
        state=state,
        settings_controller=settings,
        connection_controller=connection,
        notification_bus=bus,
        notification_controller=notifications,
        queue_controller=queue_controller,
        observe_controller=observe_controller,
        viewer_controller=viewer_controller,
        editor_controller=editor_controller,
        crossmatch_controller=crossmatch_controller,
        solve_controller=solve_controller,
        picker_controller=picker_controller,
        suggest_controller=suggest_controller,
        run_controller=run_controller,
        lightcurve_controller=lightcurve_controller,
        period_controller=period_controller,
        quality_controller=quality_controller,
        mover_controller=mover_controller,
        scan_controller=scan_controller,
        hr_diagram_controller=hr_diagram_controller,
        drift_controller=drift_controller,
    )


@pytest.fixture()
def window(qt_app):
    from seestar_controller.qt.app import SeestarWindow

    win = SeestarWindow(
        qt_app.qt_app,
        qt_app.state,
        settings_controller=qt_app.settings_controller,
        connection_controller=qt_app.connection_controller,
        notification_bus=qt_app.notification_bus,
        queue_controller=qt_app.queue_controller,
        observe_controller=qt_app.observe_controller,
        viewer_controller=qt_app.viewer_controller,
        editor_controller=qt_app.editor_controller,
        crossmatch_controller=qt_app.crossmatch_controller,
        solve_controller=qt_app.solve_controller,
        picker_controller=qt_app.picker_controller,
        suggest_controller=qt_app.suggest_controller,
        run_controller=qt_app.run_controller,
        lightcurve_controller=qt_app.lightcurve_controller,
        period_controller=qt_app.period_controller,
        quality_controller=qt_app.quality_controller,
        mover_controller=qt_app.mover_controller,
        scan_controller=qt_app.scan_controller,
        hr_diagram_controller=qt_app.hr_diagram_controller,
        drift_controller=qt_app.drift_controller,
    )
    yield win
    win.toasts.detach()
    win.close()
    win.deleteLater()


# --- navigation ---------------------------------------------------------------


def test_window_has_sidebar_row_and_stack_page_per_view(window):
    from seestar_controller.qt.views import NAVIGATION, QT_VIEWS, NavGroup

    # ui-layout ticket 01: the sidebar renders the grouped NAVIGATION
    # registry — one row per QT_VIEWS entry plus one non-selectable header
    # row per NavGroup (Image, Science)
    group_count = sum(1 for node in NAVIGATION if isinstance(node, NavGroup))
    assert group_count == 2
    assert window.sidebar.count() == len(QT_VIEWS) + group_count
    assert window.view_stack.count() == len(QT_VIEWS)
    for view in QT_VIEWS:
        page = window.view_page(view.id)
        assert page.property("view_id") == view.id
    # group headers carry no view id and are not selectable
    from PySide6.QtCore import Qt

    headers = [
        window.sidebar.item(i)
        for i in range(window.sidebar.count())
        if window.sidebar.item(i).data(Qt.ItemDataRole.UserRole) is None
    ]
    assert [h.text() for h in headers] == ["Image", "Science"]
    for header in headers:
        assert header.flags() == Qt.ItemFlag.NoItemFlags
    # initial selection follows the pure state
    assert window.state.current_view_id == DEFAULT_VIEW_ID
    assert window.view_stack.currentWidget().property("view_id") == DEFAULT_VIEW_ID


def test_observe_page_is_the_ported_view_wired_to_shared_controllers(qt_app, window):
    from seestar_controller.qt.astrometry_view import DriftPlotView
    from seestar_controller.qt.finding_chart_view import FindingChartView
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.qt.visibility_view import VisibilityView

    page = window.view_page("observe")
    assert isinstance(page, ObserveView)
    assert page.controller is qt_app.observe_controller
    assert page.queue_controller is qt_app.queue_controller
    assert page.queue_editor.controller is qt_app.queue_controller
    # pyside6-migration ticket 10: the Observe page also carries the ported
    # night-timeline view (fed by the shared queue controller + the app
    # state's live settings, with the window's open_settings hook) and the
    # drift plot (driven by the shared drift controller following the viewer)
    assert isinstance(page.visibility_view, VisibilityView)
    assert page.visibility_view.queue_controller is qt_app.queue_controller
    assert page.visibility_view.on_open_settings == window.open_settings
    # ui-layout ticket 03: the Plan page also carries the finding-chart
    # panel (fed by the shared queue controller; the star lookup defaults to
    # the catalog facade's cone search)
    assert isinstance(page.finding_chart, FindingChartView)
    assert page.finding_chart.queue_controller is qt_app.queue_controller
    assert isinstance(page.drift_plot, DriftPlotView)
    assert page.drift_controller is qt_app.drift_controller
    assert page.drift_plot.controller is qt_app.drift_controller
    assert window.drift_controller is qt_app.drift_controller
    assert qt_app.drift_controller.viewer_controller is qt_app.viewer_controller
    # ui-layout ticket 02: the scope/environment widgets moved OFF the
    # Observe page onto the Status page (preview, dew-heater/LP toggles +
    # power slider, telemetry, weather) — this page keeps the queue editor,
    # plan group and night controls
    assert not hasattr(page, "heater_switch")
    assert not hasattr(page, "lp_filter_switch")
    assert not hasattr(page, "preview_stack")
    assert page.plan_group is not None
    assert page.sections == (page.visibility_view, page.finding_chart, page.drift_plot)


def test_status_page_carries_the_moved_widgets_and_the_toast_hook(qt_app, window):
    """ui-layout ticket 02: the Status page carries the connection panel
    (moved out of the toolbar), the live preview, the scope toggles +
    telemetry panel, the weather panel and the read-only queue preview, all
    wired to the app's shared controllers; the scope-toggle RPC errors go
    through the window's toast presenter (show_toast passed via build_view).
    """
    from PySide6.QtWidgets import QLabel

    from seestar_controller.qt.connection_panel import ConnectionPanel
    from seestar_controller.qt.scope_panels import (
        PreviewWidget,
        ScopeControlsPanel,
        WeatherPanel,
    )
    from seestar_controller.qt.status_view import StatusView

    page = window.view_page("status")
    assert isinstance(page, StatusView)
    assert page.view_id == "status"
    assert isinstance(page.connection_panel, ConnectionPanel)
    assert page.connection_panel.controller is qt_app.connection_controller
    assert isinstance(page.preview, PreviewWidget)
    assert isinstance(page.scope_controls, ScopeControlsPanel)
    assert isinstance(page.weather_panel, WeatherPanel)
    assert page.observe_controller is qt_app.observe_controller
    assert page.queue_controller is qt_app.queue_controller
    assert page.queue_editor.read_only is True
    # the scope-toggle toast hook: show_toast is the window's presenter
    assert page.scope_controls._show_toast is not None
    page.scope_controls._show_toast("dew heater test toast")
    qt_app.qt_app.processEvents()  # the zero-timer invoke_on_main lands
    toast_texts = [
        lb.text() for t in window.toast_area.toasts for lb in t.findChildren(QLabel)
    ]
    assert any("dew heater test toast" in text for text in toast_texts)


def test_sidebar_selection_switches_stack_and_pure_state(window):
    window.show_view("enhance")
    assert window.view_stack.currentWidget().property("view_id") == "enhance"
    assert window.state.current_view_id == "enhance"
    # clicking the sidebar row directly works too
    row = next(
        i
        for i in range(window.sidebar.count())
        if window.sidebar.item(i).data(Qt.ItemDataRole.UserRole) == "photometry"
    )
    window.sidebar.setCurrentRow(row)
    assert window.view_stack.currentWidget().property("view_id") == "photometry"
    assert window.state.current_view_id == "photometry"


def test_showing_every_sidebar_page_offscreen_smoke(qapp, window):
    """qa-smoke issues 01+07 regression: SHOW every page offscreen —
    ``window.show()`` + ``sidebar.setCurrentRow(row)`` (->
    ``QStackedLayout::setCurrentIndex``) + ``processEvents`` — and assert no
    exception. showEvent-time crashes only fire on a real show (e.g. issue
    01: ``TrendPlot.window`` shadowing ``QWidget.window()`` made matplotlib's
    ``showEvent`` raise inside C++ event delivery and segfault shiboken on
    the first show of the Lightcurve page while the never-showing suite
    stayed green); a segfault here kills the xdist worker, failing the run."""
    from seestar_controller.qt.views import QT_VIEWS

    assert window.sidebar.count() > len(QT_VIEWS)  # + the Image/Science headers
    window.show()
    qapp.processEvents()
    assert window.isVisible()
    for row in range(window.sidebar.count()):
        before = window.view_stack.currentWidget()
        window.sidebar.setCurrentRow(row)  # fires _on_sidebar_changed -> setCurrentIndex
        qapp.processEvents()
        page = window.view_stack.currentWidget()
        view_id = window.sidebar.item(row).data(Qt.ItemDataRole.UserRole)
        if view_id is None:
            # a group header (ui-layout ticket 01): non-selectable — the page
            # is unchanged and the current row is restored off the header
            assert page is before
            assert window.sidebar.currentRow() != row
            continue
        assert page.property("view_id") == view_id
        assert page.isVisible()  # the page really received its showEvent
        qapp.processEvents()
    # the Lightcurve page (issue 01's crasher) was among them and its
    # session-quality section's trend plots are shown with it
    lightcurve_row = next(
        i
        for i in range(window.sidebar.count())
        if window.sidebar.item(i).data(Qt.ItemDataRole.UserRole) == "lightcurve"
    )
    window.sidebar.setCurrentRow(lightcurve_row)
    qapp.processEvents()
    quality_view = window.view_page("lightcurve").quality_view
    assert quality_view.isVisible()
    assert quality_view.fwhm_plot.isVisible()
    window.hide()
    qapp.processEvents()


# --- qa-smoke issue 02: window min size + scrollable pages at 1280x800 -------


def test_window_minimum_size_hint_fits_a_normal_1280x800_display(qapp, window):
    """qa-smoke issue 02 regression: a ``QStackedLayout`` takes the MAX of
    its hints over ALL pages (hidden ones included), which used to push the
    window's ``minimumSizeHint`` to 1244x1662 — taller than a normal
    display, so real screens clamped the window and squeezed page bottoms.
    The stack's explicit minimum is now capped (app.VIEW_STACK_MIN_*), so
    the hint fits 1280x800 and the window really resizes to 1280x800."""
    hint = window.minimumSizeHint()
    assert hint.width() <= 1280
    assert hint.height() <= 800
    window.show()
    qapp.processEvents()
    window.resize(1280, 800)
    qapp.processEvents()
    # the offscreen QPA clamps a resize below the minimum hint — if the hint
    # were still > 1280x800 this would NOT stick at 1280x800
    assert (window.width(), window.height()) == (1280, 800)
    window.hide()
    qapp.processEvents()


def test_status_page_scope_panels_fully_visible_at_1280x800(qapp, window):
    """qa-smoke issue 02 regression, retargeted by ui-layout ticket 02: at
    a normal 1280x800 window the Status page's LEFT PANE lives in a
    QScrollArea (status_page.left_pane_scroll) instead of a plain splitter
    widget, so its content (the scope controls + weather panels) keeps its
    natural height (no more 0-height weather rows) and scrolls into view.
    Asserts the Weather group + all 9 row labels have nonzero height and,
    once scrolled into view, are FULLY visible (visibleRegion covers the
    widget's geometry); the Scope-status group and the read-only
    QueueEditor are likewise reachable with nonzero height.

    The data gating is untouched: rows still read "—" until a session is
    open — only the layout/visibility is asserted here.
    """
    from PySide6.QtWidgets import QFormLayout

    window.show()
    qapp.processEvents()
    window.resize(1280, 800)
    qapp.processEvents()
    window.show_view("status")
    qapp.processEvents()
    assert (window.width(), window.height()) == (1280, 800)
    page = window.view_page("status")

    weather = page.weather_panel.weather_group()
    form = weather.layout()
    row_labels = [
        form.itemAt(row, QFormLayout.ItemRole.FieldRole).widget()
        for row in range(form.rowCount())
    ]
    assert len(row_labels) == 9  # temperature … conditions
    # nonzero height even before scrolling: the scroll area keeps the pane's
    # natural height instead of squeezing the rows to 0 (the old bug)
    assert weather.height() > 0
    for label in row_labels:
        assert label.height() > 0

    scroll = page.left_pane_scroll
    assert scroll.widget() is not None
    # scroll the weather group into view: it and every row label must be
    # FULLY visible (visibleRegion bounding rect == the widget's size)
    scroll.ensureWidgetVisible(weather, 0, 0)
    qapp.processEvents()
    assert not weather.visibleRegion().isEmpty()
    assert weather.visibleRegion().boundingRect().size() == weather.size()
    for label in row_labels:
        assert not label.visibleRegion().isEmpty()
        assert label.visibleRegion().boundingRect().size() == label.size()
        assert label.height() > 0
    # data gating unchanged: rows read "—" with no session open
    assert set(page.weather_panel.weather_rows().values()) == {"—"}

    # the other left-pane groups are reachable and fully rendered too
    scope_status = page.scope_controls.scope_status_group
    for group in (scope_status,):
        assert group.height() > 0
        scroll.ensureWidgetVisible(group, 0, 0)
        qapp.processEvents()
        assert not group.visibleRegion().isEmpty()
        assert group.visibleRegion().boundingRect().size() == group.size()
    # the read-only queue preview (right pane) renders with nonzero height
    queue_editor = page.queue_editor
    assert queue_editor.height() > 0
    # the Observe (Plan) page still renders its plan group + queue editor
    observe_page = window.view_page("observe")
    for group in (observe_page.plan_group, observe_page.queue_editor):
        assert group.height() > 0
    window.hide()
    qapp.processEvents()


def test_no_page_renders_zero_height_labels_at_1280x800(qapp, window):
    """qa-smoke issue 02 regression, all pages: shown at a normal 1280x800
    window, every page renders without 0-height visible labels (the tall
    pages — Observe, Lightcurve, Photometry — scroll internally instead of
    being squeezed; before the fix the Lightcurve page had 2 zero-height
    labels and the Observe weather rows were all 0-height)."""
    from PySide6.QtWidgets import QLabel

    from seestar_controller.qt.views import QT_VIEWS

    window.show()
    qapp.processEvents()
    window.resize(1280, 800)
    qapp.processEvents()
    assert (window.width(), window.height()) == (1280, 800)
    for view in QT_VIEWS:
        window.show_view(view.id)
        qapp.processEvents()
        page = window.view_stack.currentWidget()
        assert page.isVisible()
        zero_height = [
            label
            for label in page.findChildren(QLabel)
            if label.isVisible() and label.width() > 0 and label.height() == 0
        ]
        assert zero_height == [], f"{view.id}: 0-height visible labels {zero_height}"
    window.hide()
    qapp.processEvents()


def test_lightcurve_page_is_wired_to_the_shared_analysis_controllers(qt_app, window):
    """pyside6-migration ticket 06: the Lightcurve page is wired to the app's
    shared pure analysis controllers (the lightcurve controller follows the
    shared viewer controller; the period controller is bound to it)."""
    from seestar_controller.qt.lightcurve_view import LightcurvePage

    page = window.view_page("lightcurve")
    assert isinstance(page, LightcurvePage)
    assert page.lightcurve_controller is qt_app.lightcurve_controller
    assert page.period_controller is qt_app.period_controller
    assert page.lightcurve_view.controller is qt_app.lightcurve_controller
    assert page.period_view.controller is qt_app.period_controller
    assert page.period_view.controller.lightcurve_controller is qt_app.lightcurve_controller
    # pyside6-migration ticket 07: the session-quality section of the page
    # is wired to the shared quality controller (which follows the viewer)
    assert page.quality_controller is qt_app.quality_controller
    assert page.quality_view.controller is qt_app.quality_controller
    assert qt_app.quality_controller.viewer_controller is qt_app.viewer_controller
    window.show_view("lightcurve")
    assert window.view_stack.currentWidget().property("view_id") == "lightcurve"
    assert window.state.current_view_id == "lightcurve"


def test_hr_diagram_page_is_wired_to_the_shared_hr_diagram_controller(qt_app, window):
    """pyside6-migration ticket 09: the H-R diagram page is wired to the
    app's shared pure H-R diagram controller (which follows the shared
    viewer controller)."""
    from seestar_controller.qt.hr_diagram_view import HrDiagramView

    page = window.view_page("hr-diagram")
    assert isinstance(page, HrDiagramView)
    assert page.view_id == "hr-diagram"
    assert page.hr_diagram_controller is qt_app.hr_diagram_controller
    assert page.controller is qt_app.hr_diagram_controller
    assert page.hr_diagram_widget.controller is qt_app.hr_diagram_controller
    assert window.hr_diagram_controller is qt_app.hr_diagram_controller
    assert qt_app.hr_diagram_controller.viewer_controller is qt_app.viewer_controller
    window.show_view("hr-diagram")
    assert window.view_stack.currentWidget().property("view_id") == "hr-diagram"
    assert window.state.current_view_id == "hr-diagram"


def test_astrometry_page_is_wired_in_the_window_navigation(qt_app, window):
    """pyside6-migration ticket 05 + ui-layout ticket 05: the Image ▸ "Solve
    & cross-match" page is a Qt-shell navigation entry (beyond the pure-layer
    views) wired to the app's shared solve AND cross-match controllers, with
    the frame list on the shared viewer controller; selecting it switches the
    stack page while the pure state keeps tracking the last pure view (the id
    is not a pure view id)."""
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.gaia_overlay_view import CrossmatchOverlayView

    page = window.view_page("astrometry")
    assert isinstance(page, AstrometryPage)
    assert page.solve_controller is qt_app.solve_controller
    assert page.crossmatch_controller is qt_app.crossmatch_controller
    assert page.viewer_controller is qt_app.viewer_controller
    assert page.solve_panel.controller is qt_app.solve_controller
    assert page.annotated_view.controller is qt_app.solve_controller
    assert isinstance(page.crossmatch_overlay, CrossmatchOverlayView)
    assert page.crossmatch_overlay.controller is qt_app.crossmatch_controller
    assert page.entries.controller is qt_app.viewer_controller
    window.show_view("astrometry")
    assert window.view_stack.currentWidget().property("view_id") == "astrometry"
    # the pure state is unchanged (astrometry is not a pure-layer view id)
    assert window.state.current_view_id == DEFAULT_VIEW_ID


def test_overlay_views_are_wired_in_the_window(qt_app, window):
    """pyside6-migration ticket 08 + ui-layout ticket 05: the Image ▸ "Solve
    & cross-match" page carries the cross-match overlay panel (moved here
    from the Enhance page), the Photometry page's Variables tab, and (since
    ui-layout ticket 07) the Science ▸ Astrometry page's Movers overlay
    are the ported overlay views — all wired to the app's shared pure
    controllers (which follow the shared viewer controller)."""
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.enhance_view import EnhancePage
    from seestar_controller.qt.gaia_overlay_view import CrossmatchOverlayView
    from seestar_controller.qt.mover_overlay_view import MoverOverlayView
    from seestar_controller.qt.movers_view import MoversPage
    from seestar_controller.qt.photometry_view import PhotometryPage
    from seestar_controller.qt.variable_scan_view import VariableScanView

    # ui-layout ticket 05: the Enhance page is the viewer + editor only
    enhance_page = window.view_page("enhance")
    assert isinstance(enhance_page, EnhancePage)
    assert not hasattr(enhance_page, "crossmatch_overlay")
    # the cross-match overlay lives on the Solve & cross-match page
    solve_page = window.view_page("astrometry")
    assert isinstance(solve_page, AstrometryPage)
    assert isinstance(solve_page.crossmatch_overlay, CrossmatchOverlayView)
    assert solve_page.crossmatch_overlay.controller is qt_app.crossmatch_controller

    page = window.view_page("photometry")
    assert isinstance(page, PhotometryPage)
    assert window.mover_controller is qt_app.mover_controller
    assert window.scan_controller is qt_app.scan_controller
    assert qt_app.mover_controller.viewer_controller is qt_app.viewer_controller
    assert qt_app.scan_controller.viewer_controller is qt_app.viewer_controller
    # ui-layout ticket 07: the Movers overlay lives on the Science ▸
    # Astrometry page, NOT in the Photometry page anymore
    movers_page = window.view_page("movers")
    assert isinstance(movers_page, MoversPage)
    assert movers_page.view_id == "movers"
    assert isinstance(movers_page.mover_overlay, MoverOverlayView)
    assert movers_page.mover_overlay.controller is qt_app.mover_controller
    assert movers_page.mover_controller is qt_app.mover_controller
    assert movers_page.viewer_controller is qt_app.viewer_controller
    assert not hasattr(page, "mover_overlay")
    # the Photometry page's tabs are the picker / results / variables widgets
    assert isinstance(page.variable_scan_view, VariableScanView)
    assert page.variable_scan_view.controller is qt_app.scan_controller
    # the tabs are the real widgets, not placeholders
    assert page.tab_widget.count() == 3
    assert page.tab_widget.widget(2) is page.variable_scan_view


def test_build_view_real_pages_and_unknown_id(qt_app):
    from seestar_controller.qt.astrometry_view import AstrometryPage
    from seestar_controller.qt.enhance_view import EnhancePage
    from seestar_controller.qt.hr_diagram_view import HrDiagramView
    from seestar_controller.qt.lightcurve_view import LightcurvePage
    from seestar_controller.qt.movers_view import MoversPage
    from seestar_controller.qt.photometry_view import PhotometryPage

    # observe + enhance + photometry + astrometry + lightcurve + hr-diagram
    # + projects are ported (tickets 01 + 03 + 04 + 05 + 06 + 09 + 12);
    # ui-layout ticket 02: status got its real Status page, ticket 04:
    # stacking got its real Image ▸ Stacking page, ticket 07: movers got its
    # real Science ▸ Astrometry page (the Movers overlay's new home)
    from seestar_controller.qt.views import (
        PlaceholderView,
        QtProjectsPage,
        QtStackingPage,
        QtStatusPage,
        build_view,
    )

    status_page = build_view("status")
    assert isinstance(status_page, QtStatusPage)
    assert status_page.view_id == "status"
    stacking_page = build_view("stacking")
    assert isinstance(stacking_page, QtStackingPage)
    assert stacking_page.view_id == "stacking"
    assert isinstance(build_view("enhance"), EnhancePage)
    assert isinstance(build_view("photometry"), PhotometryPage)
    assert isinstance(build_view("astrometry"), AstrometryPage)
    assert isinstance(build_view("lightcurve"), LightcurvePage)
    assert isinstance(build_view("hr-diagram"), HrDiagramView)
    page = build_view("projects")
    assert isinstance(page, QtProjectsPage)
    assert page.view_id == "projects"
    from seestar_controller.qt.views import QT_VIEW_IDS

    # ui-layout ticket 07: movers is the real Science ▸ Astrometry page now
    movers_page = build_view("movers")
    assert isinstance(movers_page, MoversPage)
    assert movers_page.view_id == "movers"
    # no registry id builds a placeholder anymore
    for view_id in QT_VIEW_IDS:
        assert not isinstance(build_view(view_id), PlaceholderView)
    with pytest.raises(UnknownViewError):
        build_view("no-such-view")
    # standalone observe page wires the given queue controller (explicit
    # app_state keeps the fallback off the real default config path)
    from seestar_controller.observing.queue_controller import PlanQueueController
    from seestar_controller.qt.observe_view import ObserveView
    from seestar_controller.ui.state import AppState

    controller = PlanQueueController()
    page = build_view(
        "observe", queue_controller=controller, app_state=AppState(qt_app.state.settings_path)
    )
    assert isinstance(page, ObserveView)
    assert page.queue_editor.controller is controller


# --- regression: invoke_on_main must marshal from worker threads --------------


def test_invoke_on_main_from_a_worker_thread_lands_on_the_main_thread(qapp):
    """Review blocker regression: the bound ``invoke_on_main`` must pass a
    context object to ``QTimer.singleShot`` — a context-less zero-timer
    created in a worker thread (which has no event loop) never fires. The
    pure controllers call it from worker threads (connection connect
    worker, device lifecycle handlers, executor/preview workers), so call
    it from a real thread here and assert the callback lands on the main
    thread once the event loop runs (offscreen)."""
    import threading
    import time

    from PySide6.QtCore import QEventLoop

    from seestar_controller.qt.app import invoke_on_main as app_invoke_on_main
    from seestar_controller.qt.observe_view import (
        invoke_on_main as view_invoke_on_main,
    )

    main_ident = threading.main_thread().ident
    for fn in (app_invoke_on_main, view_invoke_on_main):
        landed: list[int] = []

        def callback(landed=landed) -> None:
            landed.append(threading.get_ident())

        worker = threading.Thread(target=lambda fn=fn, callback=callback: fn(callback))
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "worker thread stuck"
        # pump the main event loop until the queued timer fires
        deadline = time.monotonic() + 5.0
        while not landed and time.monotonic() < deadline:
            qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.01)
        assert landed == [main_ident], (
            f"{fn.__module__}.invoke_on_main did not deliver the callback on "
            f"the main thread (got {landed!r})"
        )


# --- settings-dialog hook point -------------------------------------------------


def test_settings_dialog_hook_point_validates_and_persists(qt_app, window):
    dialog = window.open_settings()
    assert dialog is window.settings_dialog
    # one entry per editable key
    for key in EDITABLE_SETTINGS_KEYS:
        assert dialog.entry_for(key) is not None
    # invalid scope ip -> hard error shown, Save disabled
    dialog.set_field("scope_ip", "300.300.300.300")
    assert not dialog.save_sensitive()
    assert dialog.error_label_for("scope_ip").isVisibleTo(dialog)
    assert "not a valid IPv4" in dialog.error_label_for("scope_ip").text()
    assert not dialog.save()
    # valid values -> Save enabled, save() persists through the pure controller
    dialog.set_field("scope_ip", "192.168.1.50")
    assert dialog.save_sensitive()
    assert dialog.save()
    assert qt_app.state.get_setting("scope_ip") == "192.168.1.50"


def test_settings_action_triggers_the_dialog(window):
    assert window.settings_action is not None
    window.settings_action.trigger()
    assert window.settings_dialog is not None


# --- toasts (notification plumbing) ----------------------------------------------


def test_toasts_bridge_the_pure_bus(qapp, window):
    from PySide6.QtWidgets import QLabel

    bus = window.toasts.bus
    bus.push(
        Notification(
            severity=NotificationSeverity.ERROR,
            source="test",
            title="Scope error",
            message="something failed",
        )
    )
    qapp.processEvents()  # the zero-timer invoke_on_main lands
    assert len(window.toasts.toasts) == 1
    assert len(window.toast_area.toasts) == 1
    row = window.toast_area.toasts[0]
    # the toast row shows "<title>: <message>"
    labels = row.findChildren(QLabel)
    assert any("Scope error: something failed" in lb.text() for lb in labels)

    # detach stops the flow
    window.toasts.detach()
    bus.push(
        Notification(
            severity=NotificationSeverity.INFO,
            source="test",
            title="after detach",
            message="",
        )
    )
    qapp.processEvents()
    assert len(window.toasts.toasts) == 1


def test_toast_timeouts_by_severity():
    from seestar_controller.qt.toast import DEFAULT_TOAST_TIMEOUT, TOAST_TIMEOUTS

    assert TOAST_TIMEOUTS[NotificationSeverity.ERROR] > TOAST_TIMEOUTS[
        NotificationSeverity.INFO
    ]
    assert TOAST_TIMEOUTS[NotificationSeverity.WARNING] > TOAST_TIMEOUTS[
        NotificationSeverity.INFO
    ]
    assert DEFAULT_TOAST_TIMEOUT > 0


# --- theme -----------------------------------------------------------------------


def test_apply_dark_theme_drives_color_scheme(qapp):
    from seestar_controller.qt.app import apply_dark_theme

    # the offscreen platform may report ColorScheme.Unknown regardless, so
    # assert the call applies without error and yields a valid enum member
    apply_dark_theme(True)
    assert isinstance(qapp.styleHints().colorScheme(), Qt.ColorScheme)
    apply_dark_theme(False)
    assert isinstance(qapp.styleHints().colorScheme(), Qt.ColorScheme)


# --- settings dialog: the Locations section (multi-location ticket 01) ------------------
#
# The dialog edits the named locations (list + add/edit/remove + default
# picker) as working copies committed through update(locations=...,
# default_location=...) on Save; the pure layer validates them (reusing the
# site validators). These tests drive the widget through its public helpers.

HOME = {
    "name": "Home",
    "latitude": "48.1373",
    "longitude": "11.5755",
    "elevation_m": "520",
    "timezone": "Europe/Berlin",
}
TRAVEL = {
    "name": "Travel",
    "latitude": "-33.8688",
    "longitude": "151.209",
    "elevation_m": "58",
    "timezone": "Australia/Sydney",
}


def _settings_dialog(qt_app):
    from seestar_controller.qt.settings_dialog import SettingsDialog

    return SettingsDialog(qt_app.settings_controller)


def test_settings_dialog_locations_section_add_default_and_save(qapp, qt_app):
    dialog = _settings_dialog(qt_app)
    try:
        # starts empty: no rows, the default picker is disabled, Save is enabled
        assert dialog.location_names() == []
        assert dialog.locations_list_widget().count() == 0
        assert not dialog.default_location_combo().isEnabled()
        assert dialog.save_sensitive()
        # adding the first location makes it the default
        dialog.add_location(HOME)
        assert dialog.location_names() == ["Home"]
        assert dialog.locations_list_widget().count() == 1
        assert "(default)" in dialog.locations_list_widget().item(0).text()
        assert dialog.default_location() == "Home"
        assert dialog.default_location_combo().currentText() == "Home"
        # a second location does not steal the default
        dialog.add_location(TRAVEL)
        assert dialog.location_names() == ["Home", "Travel"]
        assert dialog.default_location() == "Home"
        assert "(default)" in dialog.locations_list_widget().item(0).text()
        assert "(default)" not in dialog.locations_list_widget().item(1).text()
        # the default picker switches the default at any time (travelling)
        dialog.set_default_location("Travel")
        assert dialog.default_location() == "Travel"
        assert dialog.default_location_combo().currentText() == "Travel"
        assert "(default)" in dialog.locations_list_widget().item(1).text()
        # Save persists the locations + default through the pure controller
        assert dialog.save()
        assert qt_app.state.get_setting("locations") == [HOME, TRAVEL]
        assert qt_app.state.get_setting("default_location") == "Travel"
        # ... and the visibility bridge resolves the DEFAULT location
        from seestar_controller.visibility import Site

        assert Site.from_settings(qt_app.state.settings) == Site(
            -33.8688, 151.209, 58.0, "Australia/Sydney"
        )
    finally:
        dialog.deleteLater()
        qapp.processEvents()


def test_settings_dialog_locations_edit_and_delete(qapp, qt_app):
    dialog = _settings_dialog(qt_app)
    try:
        dialog.add_location(HOME)
        dialog.add_location(TRAVEL)
        dialog.set_default_location("Travel")
        # editing (rename + coordinates) keeps the default pointing at it
        dialog.edit_location("Travel", {**TRAVEL, "name": "Road trip", "latitude": "-35.28"})
        assert dialog.location_names() == ["Home", "Road trip"]
        assert dialog.default_location() == "Road trip"
        assert dialog.locations()[1]["latitude"] == "-35.28"
        # deleting the default falls back to the first remaining location
        dialog.delete_location("Road trip")
        assert dialog.location_names() == ["Home"]
        assert dialog.default_location() == "Home"
        assert dialog.default_location_combo().count() == 1
        # deleting the last location unsets the default and disables the picker
        dialog.delete_location("Home")
        assert dialog.location_names() == []
        assert dialog.default_location() == ""
        assert not dialog.default_location_combo().isEnabled()
        assert dialog.save()
        assert qt_app.state.get_setting("locations") == []
        assert qt_app.state.get_setting("default_location") == ""
    finally:
        dialog.deleteLater()
        qapp.processEvents()


def test_settings_dialog_locations_invalid_add_raises_and_save_stays_clean(qapp, qt_app):
    from seestar_controller.ui.state import SettingsValidationError

    dialog = _settings_dialog(qt_app)
    try:
        with pytest.raises(SettingsValidationError):
            dialog.add_location({**HOME, "latitude": "999"})
        with pytest.raises(SettingsValidationError):
            dialog.add_location({**HOME, "name": ""})
        # nothing was added; the dialog is still saveable with the defaults
        assert dialog.location_names() == []
        assert dialog.save_sensitive()
        assert dialog.save()
        assert qt_app.state.get_setting("locations") == []
    finally:
        dialog.deleteLater()
        qapp.processEvents()


def test_settings_dialog_listener_refreshes_the_locations_section(qapp, qt_app):
    dialog = _settings_dialog(qt_app)
    try:
        assert dialog.location_names() == []
        # an external settings change (e.g. another dialog instance) refreshes
        # the open dialog's list + default picker through the observer
        qt_app.settings_controller.update(
            locations=[dict(HOME), dict(TRAVEL)], default_location="Travel"
        )
        qapp.processEvents()
        assert dialog.location_names() == ["Home", "Travel"]
        assert dialog.default_location() == "Travel"
        assert dialog.locations_list_widget().count() == 2
        assert dialog.default_location_combo().currentText() == "Travel"
    finally:
        dialog.deleteLater()
        qapp.processEvents()


def test_location_editor_dialog_validates_live(qapp):
    from seestar_controller.qt.settings_dialog import LocationEditorDialog

    editor = LocationEditorDialog(None, existing_names=("Home",))
    try:
        assert not editor.ok_button.isEnabled()  # empty name is invalid
        editor.set_field("name", "Home")  # duplicate name
        assert not editor.ok_button.isEnabled()
        assert "already exists" in editor.error_label_for("name").text()
        editor.set_field("name", "Travel")
        editor.set_field("latitude", "-33.8688")
        editor.set_field("longitude", "151.209")
        editor.set_field("elevation_m", "58")
        editor.set_field("timezone", "Australia/Sydney")
        assert editor.is_valid()
        assert editor.ok_button.isEnabled()
        assert editor.location_dict() == TRAVEL
        # an invalid field blocks OK again and shows the field-named error
        editor.set_field("latitude", "999")
        assert not editor.ok_button.isEnabled()
        assert "latitude" in editor.error_label_for("latitude").text()
        assert editor.error_label_for("latitude").isVisibleTo(editor)
        editor.set_field("latitude", "-33.8688")
        editor.set_field("timezone", "Not/AZone")
        assert not editor.ok_button.isEnabled()
        assert "timezone" in editor.error_label_for("timezone").text()
    finally:
        editor.deleteLater()
        qapp.processEvents()

    # editing an existing location allows keeping its own name
    editor = LocationEditorDialog(HOME, existing_names=("Home", "Travel"))
    try:
        assert editor.is_valid()  # HOME is valid and its own name is allowed
        assert editor.location_dict() == HOME
        editor.set_field("name", "Travel")  # ... but not another location's
        assert not editor.is_valid()
        assert "already exists" in editor.error_label_for("name").text()
    finally:
        editor.deleteLater()
        qapp.processEvents()
