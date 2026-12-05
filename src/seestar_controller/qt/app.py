"""The PySide6 (Qt for Python) application shell — the WIDGET layer of the
:mod:`seestar_controller.qt` package (pyside6-migration ticket 01).

This module imports ``PySide6`` at module top (widget module — the pure
layer :mod:`seestar_controller.ui.state` never imports this). Entry points:

- ``seestar-controller gui`` (the CLI imports this module lazily, so the CLI
  still works on machines without PySide6 — install the GUI with
  ``uv sync --extra gui``, pure pip wheels, no system packages needed), or
- ``uv run python -m seestar_controller.qt.app``.

Install (pure pip — PySide6 ships official manylinux wheels covering CPython
3.14)::

    uv sync --extra gui

On desktop Linux the Qt runtime may still ask for system libs at LAUNCH time
(libGL, libxkbcommon, …) — install them only if Qt complains; they are not
needed to install. Widget tests run headless with
``QT_QPA_PLATFORM=offscreen``.

Window layout (documented choice): a :class:`QMainWindow` with a top
:class:`QToolBar` (the Qt stand-in for the GTK header bar) holding the
:class:`~seestar_controller.qt.connection_panel.ConnectionPanel` on the
left (pyside6-migration ticket 02 — Connect/Disconnect button + status
label) and a notifications button on the right (opens the user-invoked
:class:`~seestar_controller.qt.notification_log.NotificationLogDialog`);
the central widget is a vertical box: a horizontal :class:`QSplitter`
(sidebar :class:`QListWidget` with one row per
:data:`~seestar_controller.qt.views.QT_VIEWS` entry — the pure-layer views
plus the Qt-only astrometry page — + a :class:`QStackedWidget` with
one page per view) on top and a :class:`ToastArea` at the bottom (ticket 04
— non-modal notification toasts). Selecting a sidebar row switches the
stack page and updates the pure-layer
:class:`~seestar_controller.ui.state.AppState` (single source of truth for
the current view; Qt-only pages keep the last pure view there).

Settings (ui-shell ticket 02 hook point): the **App > Settings…** menu
action presents a :class:`~seestar_controller.qt.settings_dialog.SettingsDialog`
bound to the app's shared
:class:`~seestar_controller.ui.settings.SettingsController`.

Connection + notifications (ui-shell tickets 03 + 04, ported in
pyside6-migration ticket 02): the application owns a
:class:`~seestar_controller.ui.connection.ConnectionController` over the
same settings (its ``invoke_on_main`` is :func:`invoke_on_main` — a
zero-timer WITH the ``QApplication`` as context object, marshalling onto
the Qt main thread, so worker-thread results and device lifecycle events
are applied on the main thread) and a shared
:class:`~seestar_controller.ui.notifications.NotificationBus` +
:class:`~seestar_controller.ui.notifications.NotificationController`. The
window's toolbar carries a
:class:`~seestar_controller.qt.connection_panel.ConnectionPanel` observing
the connection controller, and a notifications button (plus the App >
Notifications… action) that opens the user-invoked
:class:`~seestar_controller.qt.notification_log.NotificationLogDialog`
listing the bus log; a
:class:`~seestar_controller.qt.toast.NotificationToasts` presenter turns bus
notifications into non-modal toasts on the :class:`ToastArea` (its "View"
button opens the same log dialog).

Observing (tickets 01 + 03): the application owns a shared
:class:`~seestar_controller.observing.queue_controller.PlanQueueController`
and a shared
:class:`~seestar_controller.observing.observe_controller.ObserveController`
binding connection + queue + night executor + preview stream + notification
bus (its ``invoke_on_main`` is :func:`invoke_on_main`, like the connection
controller's). The window passes both to the Observe page
(:func:`seestar_controller.qt.views.build_view`), whose queue editor edits
the queue and whose preview/progress/controls render the observe
controller's snapshots.

Enhance (image-enhance tickets 01 + 03 + 04, pyside6-migration ticket 03):
the application owns a shared
:class:`~seestar_controller.enhance.viewer_controller.ViewerController`, a
shared
:class:`~seestar_controller.enhance.editor_controller.EditorController` over
it (its ``invoke_on_main`` is :func:`invoke_on_main`, so worker-thread render
results land on the Qt main thread), a shared
:class:`~seestar_controller.gaia.overlay.CrossmatchController` and a shared
:class:`~seestar_controller.astrometry.controller.SolveController` following
the viewer controller. The window passes all four to the Enhance page, whose
editor (frame list + sliders | before/after preview + persistence buttons)
and solve panel render their snapshots; the page reports solve/export
outcomes through ``show_toast`` (the window's toast presenter).

Photometry (pyside6-migration ticket 04): the application owns a shared
:class:`~seestar_controller.photometry.picking.PickController` following the
shared viewer controller, a shared
:class:`~seestar_controller.photometry.suggest.SuggestionController` bound to
the pick controller and configured with the comp-search radius from the
settings (kept in sync by a settings listener), and a shared
:class:`~seestar_controller.photometry.run.RunController` bound to the pick
controller (its ``invoke_on_main`` is :func:`invoke_on_main`, so
worker-thread run store calls and notifications land on the Qt main
thread). The window passes all four to the Photometry page, whose star
picker + suggestions panel + results panel render their snapshots.

Astrometry (pyside6-migration ticket 05): the **Astrometry** page
(``build_view("astrometry")`` — a Qt-shell navigation entry beyond the
pure-layer view list) reuses the shared
:class:`~seestar_controller.astrometry.controller.SolveController` (which
follows the shared viewer controller, marshalling worker-thread results via
:func:`invoke_on_main`): its solve controls (the ticket-03 solve panel) and
its annotated-image canvas with the WCS overlay (rendered through the
controller's public annotated-export on a worker thread) both follow the
stack open in the shared viewer.

Analysis views (pyside6-migration ticket 06): the **Lightcurve** page
(``build_view("lightcurve")``) is driven by the shared
:class:`~seestar_controller.analysis.lightcurve.LightcurveController`
(following the shared viewer controller, so the open project becomes the
lightcurve's project) and the shared
:class:`~seestar_controller.analysis.fold.PeriodController` bound to it —
both marshalling worker-thread results via :func:`invoke_on_main`.

Overlay views (pyside6-migration ticket 08): the **Enhance** page carries
the cross-match overlay panel
(:class:`~seestar_controller.qt.gaia_overlay_view.CrossmatchOverlayView`,
driven by the shared
:class:`~seestar_controller.gaia.overlay.CrossmatchController` following the
shared viewer controller), and the **Photometry** page's **Variables** /
**Movers** tabs are the ported
:class:`~seestar_controller.qt.variable_scan_view.VariableScanView` and
:class:`~seestar_controller.qt.mover_overlay_view.MoverOverlayView`, driven
by the shared
:class:`~seestar_controller.variable_scan.controller.ScanController` and
:class:`~seestar_controller.moving_objects.overlay.MoverController` (both
following the shared viewer controller's project, both marshalling
worker-thread results onto the Qt main thread via :func:`invoke_on_main`).
The window passes them down via :func:`seestar_controller.qt.views.build_view`.

Frame quality (pyside6-migration ticket 07): the Lightcurve page also
carries the session-quality section
(:class:`~seestar_controller.qt.quality_view.SessionQualityView` — the
per-frame quality table + summary card + FWHM / background / airmass trend
plots), driven by the shared
:class:`~seestar_controller.frame_quality.QualityController` (following
the shared viewer controller, so the open project becomes the quality
trends' project; its ``invoke_on_main`` is :func:`invoke_on_main`, so
worker-thread store reads + notifications land on the Qt main thread). The
window passes it down to the Lightcurve page via
:func:`seestar_controller.qt.views.build_view`.

H-R diagram (pyside6-migration ticket 09): the **H-R diagram** page
(``build_view("hr-diagram")``) is driven by the shared
:class:`~seestar_controller.hr_diagram.HrDiagramController` (following the
shared viewer controller, so the open project becomes the diagram's project
and its open cross-matched stack is auto-selected; its ``invoke_on_main``
is :func:`invoke_on_main`, so worker-thread store reads + notifications land
on the Qt main thread). The window passes it down via
:func:`seestar_controller.qt.views.build_view`.

Visibility timeline + observing panels (pyside6-migration ticket 10): the
**Observe** page additionally carries the ported night-timeline view
(:class:`~seestar_controller.qt.visibility_view.VisibilityView` — reads the
observing site from the app state's live settings, with the window's
``open_settings`` as the unset-site placeholder's Open Settings hook) and the
ported drift plot (:class:`~seestar_controller.qt.astrometry_view.DriftPlotView`,
driven by the shared
:class:`~seestar_controller.astrometry.DriftController` following the shared
viewer controller, its ``invoke_on_main`` is :func:`invoke_on_main`). The
window passes ``drift_controller`` / ``app_state`` / ``on_open_settings`` down
via :func:`seestar_controller.qt.views.build_view`; the Observe page's
**Session log** button opens the ported
:class:`~seestar_controller.qt.session_log_dialog.SessionLogDialog` (the
capture's event log + the embedded session-report panel).

The other pages are placeholders until their follow-up migration tickets.

Window geometry: restored on start (``resize``) and captured on
``closeEvent`` into the pure layer, which persists it atomically to the
settings file.

Dark theme: :func:`apply_dark_theme` drives
:meth:`QStyleHints.setColorScheme` — ``Dark`` when the settings flag is on
(default), ``Light`` when off.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.analysis import LightcurveController, PeriodController
from seestar_controller.astrometry import DriftController, SolveController
from seestar_controller.enhance import EditorController, ViewerController
from seestar_controller.frame_quality import QualityController
from seestar_controller.gaia import CrossmatchController
from seestar_controller.hr_diagram import HrDiagramController
from seestar_controller.moving_objects import MoverController
from seestar_controller.observing.observe_controller import ObserveController
from seestar_controller.observing.queue_controller import PlanQueueController
from seestar_controller.photometry import (
    PickController,
    RunController,
    SuggestionController,
)
from seestar_controller.ui.connection import ConnectionController
from seestar_controller.ui.notifications import NotificationBus, NotificationController
from seestar_controller.ui.settings import SettingsController, comp_search_radius_deg
from seestar_controller.ui.state import (
    DEFAULT_WINDOW_HEIGHT,
    DEFAULT_WINDOW_WIDTH,
    AppState,
    UnknownViewError,
    load_state,
)
from seestar_controller.variable_scan import ScanController

from .connection_panel import ConnectionPanel
from .notification_log import NotificationLogDialog
from .settings_dialog import SettingsDialog
from .toast import NotificationToasts, ToastArea
from .views import QT_VIEWS, build_view

logger = logging.getLogger(__name__)

#: Application id.
APP_ID = "io.github.seestar-controller"

#: Window title.
APP_NAME = "Seestar Controller"

#: Sidebar minimum width (pixels).
SIDEBAR_WIDTH = 180


def invoke_on_main(callback: Callable[[], None]) -> None:
    """Marshal a pure-layer callback onto the Qt main thread.

    This is the ``invoke_on_main`` the app binds to the pure
    :class:`~seestar_controller.ui.connection.ConnectionController` and the
    :class:`~seestar_controller.observing.observe_controller.ObserveController`:
    blocking calls run on worker threads and their results (and the device
    lifecycle events) are applied here, on the main thread.

    The zero-timer MUST carry a context object: the pure controllers call
    this from worker threads, and a timer created without a context in a
    thread that has no event loop never fires. Passing the ``QApplication``
    (which lives in the main thread) makes Qt queue the timeout onto the
    main thread's event loop no matter which thread calls this. When no
    QApplication exists (pure unit tests with fakes), fall back to a direct
    call.
    """
    app = QApplication.instance()
    if app is not None:
        QTimer.singleShot(0, app, callback)
    else:
        callback()


def apply_dark_theme(dark: bool) -> None:
    """Apply the dark-theme flag via Qt's style hints.

    ``dark=True`` -> ``ColorScheme.Dark`` (the default — night-time use),
    ``dark=False`` -> ``ColorScheme.Light``.
    """
    hints = QApplication.styleHints()
    hints.setColorScheme(
        Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light
    )


class SeestarQtApplication(QApplication):
    """The Qt application: owns the shared pure-layer controllers.

    - ``settings_path`` — where the :class:`AppState` settings file lives
      (default: the resolved app config path; tests pass a tmp path).
    """

    def __init__(self, settings_path: str | None = None) -> None:
        super().__init__(sys.argv[:1])
        self.setApplicationName(APP_NAME)
        self.setApplicationDisplayName(APP_NAME)
        self.setOrganizationName("seestar-controller")
        self.state: AppState = load_state(settings_path)
        self.settings_controller = SettingsController(self.state)
        self.connection_controller = ConnectionController(
            self.settings_controller, invoke_on_main=invoke_on_main
        )
        self.notification_bus = NotificationBus()
        self.notification_controller = NotificationController(
            self.notification_bus,
            self.connection_controller,
            invoke_on_main=invoke_on_main,
        )
        self.queue_controller = PlanQueueController()
        self.observe_controller = ObserveController(
            self.connection_controller,
            self.queue_controller,
            self.notification_bus,
            invoke_on_main=invoke_on_main,
        )
        # Enhance page (pyside6-migration ticket 03): the shared pure-layer
        # enhance/astrometry/gaia controllers, all marshalling worker-thread
        # results onto the Qt main thread via invoke_on_main.
        self.viewer_controller = ViewerController()
        self.editor_controller = EditorController(
            self.viewer_controller, invoke_on_main=invoke_on_main
        )
        self.crossmatch_controller = CrossmatchController(
            viewer_controller=self.viewer_controller, invoke_on_main=invoke_on_main
        )
        self.solve_controller = SolveController(
            viewer_controller=self.viewer_controller, invoke_on_main=invoke_on_main
        )
        # Photometry page (pyside6-migration ticket 04): the shared pure-layer
        # photometry controllers, all marshalling worker-thread results onto
        # the Qt main thread via invoke_on_main — the pick controller follows
        # the shared viewer controller, the catalog-assist controller is bound
        # to the pick controller and configured with the comp-search radius
        # from the settings (a settings listener keeps the radius in sync),
        # and the run controller is bound to the pick controller.
        self.picker_controller = PickController(viewer_controller=self.viewer_controller)
        self.suggest_controller = SuggestionController(
            picker_controller=self.picker_controller,
            radius_deg=comp_search_radius_deg(self.settings_controller.values),
        )
        self.run_controller = RunController(
            picker_controller=self.picker_controller, invoke_on_main=invoke_on_main
        )
        # Overlay views (pyside6-migration ticket 08): the shared pure-layer
        # mover / scan controllers for the Photometry page's Movers /
        # Variables tabs, both following the shared viewer controller (the
        # open project becomes their project), marshalling worker-thread
        # results onto the Qt main thread via invoke_on_main.
        self.mover_controller = MoverController(
            viewer_controller=self.viewer_controller, invoke_on_main=invoke_on_main
        )
        self.scan_controller = ScanController(
            viewer_controller=self.viewer_controller, invoke_on_main=invoke_on_main
        )
        # Lightcurve page (pyside6-migration ticket 06): the shared pure-layer
        # analysis controllers, both marshalling worker-thread results onto
        # the Qt main thread via invoke_on_main — the lightcurve controller
        # follows the shared viewer controller (the open project becomes the
        # lightcurve's project), the period controller is bound to it.
        self.lightcurve_controller = LightcurveController(
            viewer_controller=self.viewer_controller, invoke_on_main=invoke_on_main
        )
        self.period_controller = PeriodController(
            self.lightcurve_controller, invoke_on_main=invoke_on_main
        )
        # Frame-quality section of the Lightcurve page (pyside6-migration
        # ticket 07): the shared pure-layer quality controller following the
        # shared viewer controller (the open project becomes the quality
        # trends' project), marshalling worker-thread results onto the Qt
        # main thread via invoke_on_main.
        self.quality_controller = QualityController(
            viewer_controller=self.viewer_controller, invoke_on_main=invoke_on_main
        )
        # H-R diagram page (pyside6-migration ticket 09): the shared
        # pure-layer H-R diagram controller following the shared viewer
        # controller (the open project becomes the diagram's project, and an
        # open cross-matched stack is auto-selected), marshalling
        # worker-thread results onto the Qt main thread via invoke_on_main.
        self.hr_diagram_controller = HrDiagramController(
            viewer_controller=self.viewer_controller, invoke_on_main=invoke_on_main
        )
        # Observe page sections (pyside6-migration ticket 10): the shared
        # pure-layer drift controller driving the page's drift plot — it
        # follows the shared viewer controller (the open project becomes the
        # drift plot's project), marshalling worker-thread store calls +
        # notifications onto the Qt main thread via invoke_on_main.
        self.drift_controller = DriftController(
            viewer_controller=self.viewer_controller, invoke_on_main=invoke_on_main
        )
        self.settings_controller.add_listener(self._on_settings_changed)

    def _on_settings_changed(self, values: dict[str, str]) -> None:
        """Settings observer: keep the shared photometry comp-search radius in
        sync with the configured value (set_radius is a no-op when unchanged)."""
        self.suggest_controller.set_radius(comp_search_radius_deg(values))


class SeestarWindow(QMainWindow):
    """The main window: menu bar (Settings + Notifications hook points) + top
    toolbar (connection panel + notifications button) + sidebar navigation +
    view stack + toast area.

    The pure-layer :class:`~seestar_controller.ui.state.AppState` is the
    single source of truth: the window renders it (initial view, geometry,
    theme) and writes back to it (view selection, geometry on close).
    """

    def __init__(
        self,
        app: SeestarQtApplication,
        state: AppState | None = None,
        *,
        settings_controller: SettingsController | None = None,
        connection_controller: ConnectionController | None = None,
        notification_bus: NotificationBus | None = None,
        queue_controller: PlanQueueController | None = None,
        observe_controller: ObserveController | None = None,
        viewer_controller: ViewerController | None = None,
        editor_controller: EditorController | None = None,
        crossmatch_controller: CrossmatchController | None = None,
        solve_controller: SolveController | None = None,
        picker_controller: PickController | None = None,
        suggest_controller: SuggestionController | None = None,
        run_controller: RunController | None = None,
        mover_controller: MoverController | None = None,
        scan_controller: ScanController | None = None,
        lightcurve_controller: LightcurveController | None = None,
        period_controller: PeriodController | None = None,
        quality_controller: QualityController | None = None,
        hr_diagram_controller: HrDiagramController | None = None,
        drift_controller: DriftController | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self._app = app
        self._state = state if state is not None else app.state
        self._settings_controller = (
            settings_controller
            if settings_controller is not None
            else app.settings_controller
        )
        self._connection_controller = (
            connection_controller
            if connection_controller is not None
            else app.connection_controller
        )
        self._notification_bus = (
            notification_bus if notification_bus is not None else app.notification_bus
        )
        self._queue_controller = (
            queue_controller if queue_controller is not None else app.queue_controller
        )
        self._observe_controller = (
            observe_controller if observe_controller is not None else app.observe_controller
        )
        self._viewer_controller = (
            viewer_controller if viewer_controller is not None else app.viewer_controller
        )
        self._editor_controller = (
            editor_controller if editor_controller is not None else app.editor_controller
        )
        self._crossmatch_controller = (
            crossmatch_controller
            if crossmatch_controller is not None
            else app.crossmatch_controller
        )
        self._solve_controller = (
            solve_controller if solve_controller is not None else app.solve_controller
        )
        self._picker_controller = (
            picker_controller if picker_controller is not None else app.picker_controller
        )
        self._suggest_controller = (
            suggest_controller if suggest_controller is not None else app.suggest_controller
        )
        self._run_controller = (
            run_controller if run_controller is not None else app.run_controller
        )
        self._mover_controller = (
            mover_controller if mover_controller is not None else app.mover_controller
        )
        self._scan_controller = (
            scan_controller if scan_controller is not None else app.scan_controller
        )
        self._lightcurve_controller = (
            lightcurve_controller
            if lightcurve_controller is not None
            else app.lightcurve_controller
        )
        self._period_controller = (
            period_controller
            if period_controller is not None
            else app.period_controller
        )
        self._quality_controller = (
            quality_controller
            if quality_controller is not None
            else app.quality_controller
        )
        self._hr_diagram_controller = (
            hr_diagram_controller
            if hr_diagram_controller is not None
            else app.hr_diagram_controller
        )
        self._drift_controller = (
            drift_controller
            if drift_controller is not None
            else app.drift_controller
        )
        self._settings_dialog: SettingsDialog | None = None
        self._notification_log_dialog: NotificationLogDialog | None = None

        # --- menu bar: the settings-dialog + notification-log hook points ------
        app_menu = self.menuBar().addMenu("&App")
        self._notifications_action = QAction("&Notifications…", self)
        self._notifications_action.setObjectName("notificationsAction")
        self._notifications_action.triggered.connect(self.open_notification_log)
        app_menu.addAction(self._notifications_action)
        self._settings_action = QAction("&Settings…", self)
        self._settings_action.setObjectName("settingsAction")
        self._settings_action.triggered.connect(self.open_settings)
        app_menu.addAction(self._settings_action)
        app_menu.addSeparator()
        quit_action = QAction("&Quit", self)
        quit_action.triggered.connect(self.close)
        app_menu.addAction(quit_action)

        # --- toolbar: the header-bar stand-in (connection panel left,
        # notifications button right) -------------------------------------------
        toolbar = QToolBar("main")
        toolbar.setObjectName("mainToolBar")
        toolbar.setMovable(False)
        self._connection_panel = ConnectionPanel(self._connection_controller)
        toolbar.addWidget(self._connection_panel)
        spacer = QWidget()
        spacer.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        toolbar.addWidget(spacer)
        self._notifications_button = QPushButton("Notifications")
        self._notifications_button.setObjectName("notificationsButton")
        themed = QIcon.fromTheme("view-list-symbolic")
        self._notifications_button.setIcon(themed if not themed.isNull() else QIcon())
        self._notifications_button.setToolTip("Notifications")
        self._notifications_button.clicked.connect(self.open_notification_log)
        toolbar.addWidget(self._notifications_button)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, toolbar)

        # --- central: sidebar + view stack + toast area ------------------------
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._sidebar = QListWidget()
        self._sidebar.setMinimumWidth(SIDEBAR_WIDTH)
        self._sidebar.setMaximumWidth(280)
        self._view_stack = QStackedWidget()
        for view in QT_VIEWS:
            item = QListWidgetItem(view.title)
            item.setData(Qt.ItemDataRole.UserRole, view.id)
            self._sidebar.addItem(item)
            page = build_view(
                view.id,
                queue_controller=self._queue_controller,
                observe_controller=self._observe_controller,
                viewer_controller=self._viewer_controller,
                editor_controller=self._editor_controller,
                crossmatch_controller=self._crossmatch_controller,
                solve_controller=self._solve_controller,
                picker_controller=self._picker_controller,
                suggest_controller=self._suggest_controller,
                run_controller=self._run_controller,
                mover_controller=self._mover_controller,
                scan_controller=self._scan_controller,
                lightcurve_controller=self._lightcurve_controller,
                period_controller=self._period_controller,
                quality_controller=self._quality_controller,
                hr_diagram_controller=self._hr_diagram_controller,
                drift_controller=self._drift_controller,
                app_state=self._state,
                on_open_settings=self.open_settings,
                # late binding: the toast presenter is created below, after
                # the view stack (the solve panel only toasts on user actions)
                show_toast=lambda title: self._toasts.show_toast(title),
                invoke_on_main=invoke_on_main,
            )
            page.setProperty("view_id", view.id)
            self._view_stack.addWidget(page)
        splitter.addWidget(self._sidebar)
        splitter.addWidget(self._view_stack)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([SIDEBAR_WIDTH, 1100])
        central_layout.addWidget(splitter, stretch=1)

        self._toast_area = ToastArea(central)
        central_layout.addWidget(self._toast_area)
        self.setCentralWidget(central)
        self._toasts = NotificationToasts(
            self._notification_bus,
            self._toast_area,
            invoke_on_main=invoke_on_main,
            on_open_log=self.open_notification_log,
        )

        # --- navigation: sidebar row -> stack page + pure state -----------------
        self._sidebar.currentRowChanged.connect(self._on_sidebar_changed)
        initial_id = self._state.current_view_id
        row = max(
            0,
            next(
                (i for i in range(self._sidebar.count())
                 if self._sidebar.item(i).data(Qt.ItemDataRole.UserRole) == initial_id),
                0,
            ),
        )
        self._sidebar.setCurrentRow(row)  # fires _on_sidebar_changed
        if self._state.current_view_id != initial_id:
            self._on_sidebar_changed(row)

        # --- geometry + theme from the pure state -------------------------------
        geometry = self._state.window_geometry()
        self.resize(
            int(geometry.get("width") or DEFAULT_WINDOW_WIDTH),
            int(geometry.get("height") or DEFAULT_WINDOW_HEIGHT),
        )
        apply_dark_theme(self._state.dark_theme)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def state(self) -> AppState:
        return self._state

    @property
    def sidebar(self) -> QListWidget:
        """The navigation sidebar."""
        return self._sidebar

    @property
    def view_stack(self) -> QStackedWidget:
        """The stacked view pages."""
        return self._view_stack

    @property
    def toast_area(self) -> ToastArea:
        """The toast area at the bottom of the window."""
        return self._toast_area

    @property
    def toasts(self) -> NotificationToasts:
        """The notification-toasts presenter bridging the pure bus."""
        return self._toasts

    @property
    def settings_action(self) -> QAction:
        """The App > Settings… menu action (the settings-dialog hook point)."""
        return self._settings_action

    @property
    def connection_controller(self) -> ConnectionController:
        """The shared connection controller (the toolbar panel observes it)."""
        return self._connection_controller

    @property
    def connection_panel(self) -> ConnectionPanel:
        """The toolbar connection panel (connect button + status label)."""
        return self._connection_panel

    @property
    def notification_bus(self) -> NotificationBus:
        """The shared notification bus (toasts + log read it)."""
        return self._notification_bus

    @property
    def notifications_action(self) -> QAction:
        """The App > Notifications… menu action (opens the log dialog)."""
        return self._notifications_action

    @property
    def notifications_button(self) -> QPushButton:
        """The toolbar notifications (log) button."""
        return self._notifications_button

    @property
    def notification_log_dialog(self) -> NotificationLogDialog | None:
        """The currently open notification log dialog (None when closed)."""
        return self._notification_log_dialog

    @property
    def queue_controller(self) -> PlanQueueController:
        return self._queue_controller

    @property
    def observe_controller(self) -> ObserveController:
        return self._observe_controller

    @property
    def viewer_controller(self) -> ViewerController:
        """The shared enhance viewer controller (the Enhance page renders it)."""
        return self._viewer_controller

    @property
    def editor_controller(self) -> EditorController:
        """The shared enhance editor controller (the Enhance page binds to it)."""
        return self._editor_controller

    @property
    def crossmatch_controller(self) -> CrossmatchController:
        """The shared cross-match controller (follows the viewer controller)."""
        return self._crossmatch_controller

    @property
    def solve_controller(self) -> SolveController:
        """The shared solve controller (drives the Enhance page's solve panel)."""
        return self._solve_controller

    @property
    def picker_controller(self) -> PickController:
        """The shared pick controller (drives the Photometry page's star picker)."""
        return self._picker_controller

    @property
    def suggest_controller(self) -> SuggestionController:
        """The shared catalog-assist controller (drives the suggestions panel)."""
        return self._suggest_controller

    @property
    def run_controller(self) -> RunController:
        """The shared run + results controller (drives the Photometry page's
        results panel)."""
        return self._run_controller

    @property
    def mover_controller(self) -> MoverController:
        """The shared mover controller (drives the Photometry page's Movers
        tab, pyside6-migration ticket 08)."""
        return self._mover_controller

    @property
    def scan_controller(self) -> ScanController:
        """The shared scan controller (drives the Photometry page's Variables
        tab, pyside6-migration ticket 08)."""
        return self._scan_controller

    @property
    def lightcurve_controller(self) -> LightcurveController:
        """The shared lightcurve controller (drives the Lightcurve page's
        plot + table)."""
        return self._lightcurve_controller

    @property
    def period_controller(self) -> PeriodController:
        """The shared period controller (drives the Lightcurve page's
        period-analysis panel)."""
        return self._period_controller

    @property
    def quality_controller(self) -> QualityController:
        """The shared quality controller (drives the Lightcurve page's
        session-quality section, pyside6-migration ticket 07)."""
        return self._quality_controller

    @property
    def hr_diagram_controller(self) -> HrDiagramController:
        """The shared H-R diagram controller (drives the H-R diagram page,
        pyside6-migration ticket 09)."""
        return self._hr_diagram_controller

    @property
    def drift_controller(self) -> DriftController:
        """The shared drift controller (drives the Observe page's drift plot,
        pyside6-migration ticket 10)."""
        return self._drift_controller

    @property
    def settings_dialog(self) -> SettingsDialog | None:
        """The currently open settings dialog (None when closed)."""
        return self._settings_dialog

    def view_page(self, view_id: str) -> QWidget:
        """The stacked page for a pure-layer view id."""
        for index in range(self._view_stack.count()):
            widget = self._view_stack.widget(index)
            if widget is not None and widget.property("view_id") == view_id:
                return widget
        raise KeyError(view_id)

    def open_settings(self) -> SettingsDialog:
        """Open the settings dialog bound to the shared settings controller
        (the hook point behind the App > Settings… action)."""
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(
                self._settings_controller, parent=self
            )
            self._settings_dialog.finished.connect(
                lambda _r: setattr(self, "_settings_dialog", None)
            )
        self._settings_dialog.show()
        return self._settings_dialog

    def open_notification_log(self) -> NotificationLogDialog:
        """Open the notification log dialog bound to the shared bus —
        user-invoked only (the App > Notifications… action, the toolbar
        button, a toast's "View" button); background events never open it.
        The rows are rebuilt from the bus log on every open."""
        if self._notification_log_dialog is None:
            self._notification_log_dialog = NotificationLogDialog(
                self._notification_bus, parent=self
            )
            self._notification_log_dialog.finished.connect(
                lambda _r: setattr(self, "_notification_log_dialog", None)
            )
        self._notification_log_dialog.refresh()
        self._notification_log_dialog.show()
        return self._notification_log_dialog

    def show_view(self, view_id: str) -> None:
        """Switch the stack to ``view_id`` (sidebar row + pure state follow)."""
        for i in range(self._sidebar.count()):
            if self._sidebar.item(i).data(Qt.ItemDataRole.UserRole) == view_id:
                self._sidebar.setCurrentRow(i)
                return
        raise KeyError(view_id)

    # -- internals ---------------------------------------------------------------

    def _on_sidebar_changed(self, row: int) -> None:
        item = self._sidebar.item(row)
        if item is None:
            return
        view_id = item.data(Qt.ItemDataRole.UserRole)
        self._view_stack.setCurrentIndex(row)
        try:
            if self._state.current_view_id != view_id:
                self._state.select_view(view_id)
        except UnknownViewError:
            # a Qt-only navigation entry (qt.views.EXTRA_VIEWS, e.g. the
            # astrometry page): not a pure-layer view id, so the pure state
            # keeps tracking the last pure view
            pass

    def closeEvent(self, event: QCloseEvent) -> None:
        """Capture the window geometry into the pure layer (persisted on save)
        and stop the toast presenter's bus subscription (idempotent)."""
        size: QSize = self.size()
        try:
            self._state.set_window_geometry(width=size.width(), height=size.height())
        except Exception:
            logger.debug("could not capture window geometry", exc_info=True)
        self._toasts.detach()
        super().closeEvent(event)


def run(settings_path: str | None = None) -> int:
    """Create the application + main window, show it, and run the event loop."""
    app = SeestarQtApplication(settings_path)
    window = SeestarWindow(app)
    window.show()
    return app.exec()


def main() -> int:
    """Entry point for ``seestar-controller gui``."""
    return run()


if __name__ == "__main__":
    sys.exit(main())
