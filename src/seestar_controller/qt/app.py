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
:class:`QToolBar` (the Qt stand-in for the GTK header bar) holding an
expanding spacer, then the
:class:`~seestar_controller.qt.toolbar_strip.ToolbarStrip` (ui-layout
ticket 01 — the current project name +, when connected, the scope stats:
temperature, battery/charging) and the notifications + settings buttons on
the right (the notifications button opens the user-invoked
:class:`~seestar_controller.qt.notification_log.NotificationLogDialog`,
the settings button the
:class:`~seestar_controller.qt.settings_dialog.SettingsDialog`).
ui-layout ticket 02: the toolbar keeps ONLY the strip + Notifications +
Settings — the
:class:`~seestar_controller.qt.connection_panel.ConnectionPanel`
(Connect/Disconnect + status) moved onto the **Status** page
(:class:`~seestar_controller.qt.status_view.StatusView`, built by
:func:`seestar_controller.qt.views.build_view` with ``"status"``), which
also carries the live preview, the scope toggles/telemetry, the weather
readout and a read-only plan/queue preview; the central widget is a vertical box: a horizontal :class:`QSplitter`
(sidebar :class:`QListWidget` rendering the grouped
:data:`~seestar_controller.qt.views.NAVIGATION` registry — top-level view
rows plus non-selectable group-header rows for Image / Science — +
a :class:`QStackedWidget` with one page per
:data:`~seestar_controller.qt.views.QT_VIEWS` entry) on top and
a :class:`ToastArea` at the bottom (ticket 04 — non-modal notification
toasts). Selecting a sidebar row switches the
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
Status page carries a
:class:`~seestar_controller.qt.connection_panel.ConnectionPanel` observing
the connection controller (ui-layout ticket 02 — moved off the toolbar),
and the window's toolbar carries a notifications button (plus the App >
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
the viewer controller. The window passes the viewer + editor controllers to
the Enhance page, whose editor (frame list + sliders | before/after preview +
persistence buttons) renders their snapshots; ui-layout ticket 05 moved the
solve panel and the cross-match overlay to the Image ▸ "Solve & cross-match"
page, which gets the solve + crossmatch controllers (and reports solve/export
outcomes through ``show_toast``, the window's toast presenter).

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

Solve & cross-match (pyside6-migration ticket 05, re-homed under Image as
"Solve & cross-match" by ui-layout ticket 01, combined by ui-layout ticket
05): the page (``build_view("astrometry")`` — a Qt-shell navigation entry
beyond the pure-layer view list) reuses the shared
:class:`~seestar_controller.astrometry.controller.SolveController` and the
shared :class:`~seestar_controller.gaia.overlay.CrossmatchController` (both
following the shared viewer controller, marshalling worker-thread results
via :func:`invoke_on_main`): its frame list (stacks and subs), solve controls
(the ticket-03 solve panel), annotated-image canvas with the WCS overlay
(rendered through the controller's public annotated-export on a worker
thread), and the Gaia cross-match overlay all follow the frame open in the
shared viewer — so stacks AND individual sub-frames can be solved and
cross-matched from this one page.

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
shared viewer controller), the **Photometry** page's **Variables** tab is the
ported
:class:`~seestar_controller.qt.variable_scan_view.VariableScanView`, and the
**Science ▸ Astrometry** page carries the ported
:class:`~seestar_controller.qt.mover_overlay_view.MoverOverlayView` (ui-layout
ticket 07 moved it out of the Photometry page), driven by the shared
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

Projects / offline / recent chrome (pyside6-migration ticket 12): the
application owns a shared
:class:`~seestar_controller.ui.project_controller.ProjectController` over
the same state — ``restore()`` re-opens the persisted ``last_project`` on
startup (clearing a stale one) and ``attach_controllers()`` pushes the
current project to every shared controller with a ``set_project()`` (so
``ViewerController.project`` — and every page following it — is set), the
window's Projects page (:func:`seestar_controller.qt.views.build_view`
with ``"projects"``) lists / creates / opens / deletes projects and browses
the current project's stored sessions & frames (Session report button,
frame rows opening in the shared viewer, live re-render on frame-stored
events; ui-layout ticket 04 moved the Stack subs / Stitch mosaic actions to
the Image ▸ Stacking page, built with ``"stacking"``). The window also owns
the shared
:class:`~seestar_controller.ui.mode.ModeController` (offline vs connected —
a successful connect or a normal project open switches back to connected;
the guarded :meth:`SeestarWindow.open_project_offline` switches to offline
without touching the link layer) with an offline banner + gated scope
actions (toolbar Connect button, the Observe page's night controls + live
preview), the App > **Open project (offline)…** action, and the
recent-projects list
(:class:`~seestar_controller.ui.recent.RecentProjects`, persisted next to
the settings file) surfaced as the App > **Recent projects** submenu.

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
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QColor, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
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
from seestar_controller.store.errors import ProjectError
from seestar_controller.ui.connection import ConnectionController
from seestar_controller.ui.mode import OFFLINE_BANNER_TITLE, AppMode, ModeController
from seestar_controller.ui.notifications import NotificationBus, NotificationController
from seestar_controller.ui.project_controller import ProjectController, ProjectEvent
from seestar_controller.ui.recent import RECENT_FILE_NAME, RecentProjects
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
from .status_view import StatusView
from .toast import NotificationToasts, ToastArea
from .toolbar_strip import ToolbarStrip
from .views import NAVIGATION, NavGroup, build_view

logger = logging.getLogger(__name__)

#: Application id.
APP_ID = "io.github.seestar-controller"

#: Window title.
APP_NAME = "Seestar Controller"

#: Sidebar minimum width (pixels).
SIDEBAR_WIDTH = 180

#: Minimum-size floor of the view stack (pixels) — qa-smoke issue 02: a
#: ``QStackedLayout`` takes the MAX of its size/minimum hints over ALL pages
#: (hidden ones included), which used to push the window's
#: ``minimumSizeHint`` to 1244x1662 — taller than a normal display, so real
#: screens clamped the window and squeezed page bottoms (the Observe page's
#: weather group rendered 0-height rows). Pages that need more room scroll
#: internally now (Observe left pane, Lightcurve content), so the stack's
#: explicit minimum is capped at a sane floor and the window fits a normal
#: 1280x800 screen.
VIEW_STACK_MIN_WIDTH = 1024
VIEW_STACK_MIN_HEIGHT = 480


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
        # scan controller for the Photometry page's Variables tab and the
        # mover controller for the Science ▸ Astrometry page's Movers overlay
        # (ui-layout ticket 07), both following the shared viewer controller
        # (the open project becomes their project), marshalling worker-thread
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
        # Projects page (pyside6-migration ticket 12): the shared project
        # controller over the same state (project root from settings,
        # last_project persisted). restore() re-opens the last project when
        # it still exists and clears a stale last_project otherwise;
        # attach_controllers() then pushes the current project (restored or
        # not) to every shared controller with a set_project(), and keeps
        # pushing it on every later change — so ViewerController.project (and
        # every page following it) is set.
        self.project_controller = ProjectController(self.state)
        self.project_controller.restore()
        self.project_controller.attach_controllers(
            observe=self.observe_controller,
            viewer=self.viewer_controller,
            picker=self.picker_controller,
            run=self.run_controller,
            lightcurve=self.lightcurve_controller,
            period=self.period_controller,
            quality=self.quality_controller,
            movers=self.mover_controller,
            crossmatch=self.crossmatch_controller,
            hr_diagram=self.hr_diagram_controller,
            scan=self.scan_controller,
        )
        # Offline mode (offline-analysis ticket 01, ported in ticket 12): the
        # shared mode controller (offline vs connected, default connected); a
        # successful connect switches the mode back to connected, and a
        # normal project open/create does too (the guarded offline open does
        # not — see ModeController.open_project_offline).
        self.mode_controller = ModeController()
        self.mode_controller.attach_connection(self.connection_controller)
        self.mode_controller.attach_project_controller(self.project_controller)
        # Recent projects (offline-analysis ticket 03, ported in ticket 12):
        # the recent-projects list, persisted next to the settings file.
        self.recent = RecentProjects.load(
            path=self.state.settings_path.parent / RECENT_FILE_NAME
        )
        self.settings_controller.add_listener(self._on_settings_changed)
        self._last_project_root = self.state.get_setting("project_root")

    def _on_settings_changed(self, values: dict[str, str]) -> None:
        """Settings observer: keep the shared photometry comp-search radius in
        sync with the configured value (set_radius is a no-op when unchanged),
        and re-list the projects when the project root changed (projects-view
        ticket 02 — e.g. the user fixed an unwritable root in Settings)."""
        self.suggest_controller.set_radius(comp_search_radius_deg(values))
        root = values.get("project_root", "")
        # getattr guards: tests may drive this observer with a minimal
        # namespace that only carries suggest_controller (no project state)
        project_controller = getattr(self, "project_controller", None)
        if project_controller is not None and root != getattr(self, "_last_project_root", None):
            self._last_project_root = root
            project_controller.refresh()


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
        project_controller: ProjectController | None = None,
        mode_controller: ModeController | None = None,
        recent: RecentProjects | None = None,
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
        # Projects page (pyside6-migration ticket 12): the shared project
        # controller. When the app owns one it is used (the app already
        # restored last_project and attached its controllers to it);
        # otherwise (explicit argument, or a standalone window without an app
        # controller) the given/fresh one is attached to the window's
        # controllers here, so a current-project change (Projects view
        # create/open) is pushed to all of them via their set_project().
        if project_controller is not None:
            self._project_controller = project_controller
            self._attach_project_followers()
        elif getattr(app, "project_controller", None) is not None:
            self._project_controller = app.project_controller
        else:
            self._project_controller = ProjectController(self._state)
            self._attach_project_followers()
        # Offline mode + recent projects (ticket 12), same fallback pattern.
        if mode_controller is not None:
            self._mode_controller = mode_controller
        elif getattr(app, "mode_controller", None) is not None:
            self._mode_controller = app.mode_controller
        else:
            self._mode_controller = ModeController()
            self._mode_controller.attach_connection(self._connection_controller)
            self._mode_controller.attach_project_controller(self._project_controller)
        if recent is not None:
            self._recent = recent
        elif getattr(app, "recent", None) is not None:
            self._recent = app.recent
        else:
            self._recent = RecentProjects.load(
                path=self._state.settings_path.parent / RECENT_FILE_NAME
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
        # Offline-analysis ticket 01 (ported in pyside6-migration ticket 12):
        # the "Open project (offline)…" action — opens a project directory
        # from the store WITHOUT starting the link layer (see
        # :meth:`open_project_offline`).
        self._open_offline_action = QAction("Open project (offline)…", self)
        self._open_offline_action.setObjectName("openOfflineAction")
        self._open_offline_action.triggered.connect(self._on_open_offline_action)
        app_menu.addAction(self._open_offline_action)
        # Offline-analysis ticket 03: the "Recent projects" submenu —
        # one-click reopening (one item per entry, most-recent-first, offline
        # entries labelled) plus "Clear recent projects"; rebuilt on every
        # recent-list change (see :meth:`_rebuild_recent_menu`).
        self._recent_menu = QMenu("&Recent projects", self)
        self._recent_menu.setObjectName("recentMenu")
        app_menu.addMenu(self._recent_menu)
        self._rebuild_recent_menu()
        app_menu.addSeparator()
        quit_action = QAction("&Quit", self)
        quit_action.triggered.connect(self.close)
        app_menu.addAction(quit_action)

        # --- toolbar: the header-bar stand-in (ui-layout ticket 02: the
        # connection panel moved onto the Status page — the toolbar keeps
        # only the project/scope strip + notifications + settings buttons) --
        toolbar = QToolBar("main")
        toolbar.setObjectName("mainToolBar")
        toolbar.setMovable(False)
        spacer = QWidget()
        spacer.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        toolbar.addWidget(spacer)
        # ui-layout ticket 01: the strip showing the current project name and,
        # when connected, the scope stats (temperature, battery/charging),
        # next to the Notifications + Settings buttons (the connection panel
        # is NOT here anymore — it lives on the Status page, ticket 02)
        self._toolbar_strip = ToolbarStrip(
            self._connection_controller, self._project_controller
        )
        toolbar.addWidget(self._toolbar_strip)
        self._notifications_button = QPushButton("Notifications")
        self._notifications_button.setObjectName("notificationsButton")
        themed = QIcon.fromTheme("view-list-symbolic")
        self._notifications_button.setIcon(themed if not themed.isNull() else QIcon())
        self._notifications_button.setToolTip("Notifications")
        self._notifications_button.clicked.connect(self.open_notification_log)
        toolbar.addWidget(self._notifications_button)
        self._settings_button = QPushButton("Settings")
        self._settings_button.setObjectName("settingsButton")
        themed = QIcon.fromTheme("emblem-system-symbolic")
        self._settings_button.setIcon(themed if not themed.isNull() else QIcon())
        self._settings_button.setToolTip("Settings")
        self._settings_button.clicked.connect(self.open_settings)
        toolbar.addWidget(self._settings_button)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, toolbar)

        # --- central: sidebar + view stack + toast area ------------------------
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)

        # Offline-analysis ticket 01 (ported in ticket 12): the offline-mode
        # banner, visible only in offline mode (above everything else).
        self._offline_banner = QLabel(OFFLINE_BANNER_TITLE)
        self._offline_banner.setObjectName("offlineBanner")
        self._offline_banner.setWordWrap(True)
        self._offline_banner.setStyleSheet(
            "background: #e6a817; color: #000; padding: 6px 12px;"
        )
        self._offline_banner.setVisible(False)
        central_layout.addWidget(self._offline_banner)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._sidebar = QListWidget()
        self._sidebar.setMinimumWidth(SIDEBAR_WIDTH)
        self._sidebar.setMaximumWidth(280)
        self._view_stack = QStackedWidget()
        #: view id -> sidebar row (group-header rows carry no view id)
        self._view_row: dict[str, int] = {}
        #: view id -> stack index (the view's position among QT_VIEWS)
        self._stack_index: dict[str, int] = {}
        # ui-layout ticket 01: the sidebar renders the GROUPED NAVIGATION
        # registry — top-level view rows plus non-selectable group-header
        # rows (Image, Science); one stack page per view, in flattened
        # sidebar order.
        for node in NAVIGATION:
            if isinstance(node, NavGroup):
                header = QListWidgetItem(node.label)
                header.setFlags(Qt.ItemFlag.NoItemFlags)  # non-selectable header
                header_font = header.font()
                header_font.setBold(True)
                header.setFont(header_font)
                header.setForeground(QColor("#9a9996"))
                # no UserRole data: a header row has no view id
                self._sidebar.addItem(header)
                entries = node.views
            else:
                entries = (node,)
            for view in entries:
                row = self._sidebar.count()
                item = QListWidgetItem(view.title)
                item.setData(Qt.ItemDataRole.UserRole, view.id)
                self._sidebar.addItem(item)
                self._view_row[view.id] = row
                self._stack_index[view.id] = len(self._stack_index)
                page = build_view(
                    view.id,
                    connection_controller=self._connection_controller,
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
                    # ticket 12: the Projects page is driven by the shared project
                    # controller; its stored-data frame rows open frames in the
                    # shared viewer and then switch to the Enhance view
                    project_controller=self._project_controller,
                    show_view=self.show_view,
                    # late binding: the toast presenter is created below, after
                    # the view stack (the solve panel only toasts on user actions)
                    show_toast=lambda title: self._toasts.show_toast(title),
                    invoke_on_main=invoke_on_main,
                )
                page.setProperty("view_id", view.id)
                self._view_stack.addWidget(page)
        # qa-smoke issue 02: cap the stack's minimum-size contribution (see
        # VIEW_STACK_MIN_WIDTH/HEIGHT above) so the window's minimumSizeHint
        # stays within a normal display instead of the stacked max over all
        # pages — the tall pages scroll internally instead.
        self._view_stack.setMinimumSize(
            QSize(VIEW_STACK_MIN_WIDTH, VIEW_STACK_MIN_HEIGHT)
        )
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

        # Ticket 12: record every current project in the recent list (the
        # offline flag is the mode at event time — the mode controller's own
        # listener runs first, so a NORMAL open/create has already switched
        # back to connected here; the guarded offline open re-records with
        # ``offline=True`` in :meth:`open_project_offline`), rebuild the
        # recent menu on every recent-list change, and render the mode
        # (banner + gated scope actions) on every mode change.
        self._project_controller.add_listener(self._on_project_event_recent)
        self._recent.add_listener(lambda *_a: self._rebuild_recent_menu())
        self._mode_controller.add_listener(self._on_mode_changed)
        self._on_mode_changed(self._mode_controller.mode)

        # --- navigation: sidebar row -> stack page + pure state -----------------
        self._sidebar.currentRowChanged.connect(self._on_sidebar_changed)
        initial_id = self._state.current_view_id
        row = self._view_row.get(initial_id)
        if row is None:  # not a navigable row (cannot happen for a pure id)
            row = next(iter(self._view_row.values()))
        self._sidebar.setCurrentRow(row)  # fires _on_sidebar_changed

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
    def connection_panel(self) -> ConnectionPanel | None:
        """The connection panel (connect button + status label) — moved onto
        the Status page by ui-layout ticket 02 (the toolbar keeps only the
        strip + Notifications + Settings); None when the status page is not
        built."""
        page = self.view_page("status")
        return page.connection_panel if isinstance(page, StatusView) else None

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
    def settings_button(self) -> QPushButton:
        """The toolbar settings button (opens the settings dialog, like the
        App > Settings… action)."""
        return self._settings_button

    @property
    def toolbar_strip(self) -> ToolbarStrip:
        """The toolbar strip (ui-layout ticket 01): the current project name
        +, when connected, the scope stats (temperature, battery/charging)."""
        return self._toolbar_strip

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
        """The shared solve controller (drives the Solve & cross-match page's
        solve panel)."""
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
        """The shared mover controller (drives the Science ▸ Astrometry
        page's Movers overlay, pyside6-migration ticket 08 + ui-layout
        ticket 07)."""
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
    def project_controller(self) -> ProjectController:
        """The shared project controller (the Projects page renders it,
        pyside6-migration ticket 12)."""
        return self._project_controller

    @property
    def mode_controller(self) -> ModeController:
        """The shared offline/connected mode controller (ticket 12)."""
        return self._mode_controller

    @property
    def recent(self) -> RecentProjects:
        """The recent-projects list (persisted next to the settings file,
        offline-analysis ticket 03, ported in ticket 12)."""
        return self._recent

    @property
    def offline_banner(self) -> QLabel:
        """The offline-mode banner (visible only in offline mode)."""
        return self._offline_banner

    @property
    def open_offline_action(self) -> QAction:
        """The App > Open project (offline)… action."""
        return self._open_offline_action

    @property
    def recent_menu(self) -> QMenu:
        """The App > Recent projects submenu (rebuilt on every change)."""
        return self._recent_menu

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

    # -- projects / offline / recent (pyside6-migration ticket 12) --------------

    def _attach_project_followers(self) -> None:
        """Push the current project to every window controller with a
        ``set_project()`` (projects-view ticket 01), now and on every change."""
        self._project_controller.attach_controllers(
            observe=self._observe_controller,
            viewer=self._viewer_controller,
            picker=self._picker_controller,
            run=self._run_controller,
            lightcurve=self._lightcurve_controller,
            period=self._period_controller,
            quality=self._quality_controller,
            movers=self._mover_controller,
            crossmatch=self._crossmatch_controller,
            hr_diagram=self._hr_diagram_controller,
            scan=self._scan_controller,
        )

    def open_project_offline(self, path: str | Path) -> Any:
        """Open the project at ``path`` from the project store WITHOUT
        starting the link layer or any session (offline-analysis ticket 01),
        and switch the window to offline mode (banner revealed, scope actions
        gated). Returns the opened project.

        This is pure store access through the shared project controller — the
        connection controller / link layer is never touched (no device
        factory call, no session). Store errors
        (:class:`~seestar_controller.store.errors.ProjectError`,
        ``ValueError``, ``OSError``) propagate and leave the mode unchanged.
        """
        project = self._mode_controller.open_project_offline(
            self._project_controller, path
        )
        # record the project as most recent with the offline flag — the
        # project-event listener fired while the mode was still connected
        # (the offline-open guard), so re-record now that the mode has
        # switched to offline (record dedups by path)
        self._recent.record(project.path, project.name, offline=True)
        # show the opened project's data (the Projects page lists it as current)
        self.show_view("projects")
        return project

    def _on_open_offline_action(self) -> None:
        """The Open project (offline)… action handler: ask for a project
        directory and open it offline (store only — the link layer is never
        started; see :meth:`open_project_offline`)."""
        path = QFileDialog.getExistingDirectory(self, "Open project (offline)")
        if not path:
            return
        try:
            self.open_project_offline(path)
        except (ProjectError, ValueError, OSError) as exc:
            self._toasts.show_toast(f"Cannot open offline: {exc}")

    def _on_project_event_recent(self, event: ProjectEvent) -> None:
        """Project-controller listener: record the current project in the
        recent list. The offline flag is the mode at event time — the mode
        controller's own listener runs first, so a NORMAL open/create has
        already switched back to connected here; the guarded offline open
        re-records with ``offline=True`` in :meth:`open_project_offline`."""
        if event.current is None:
            return
        self._recent.record(
            event.current.path,
            event.current.name,
            offline=self._mode_controller.is_offline,
        )

    def _rebuild_recent_menu(self) -> None:
        """Rebuild the App > Recent projects submenu: one item per entry
        (most-recent-first, offline entries labelled "(offline)"), a
        separator + "Clear recent projects" when non-empty, else a disabled
        placeholder."""
        menu = self._recent_menu
        menu.clear()
        entries = self._recent.entries
        if entries:
            for entry in entries:
                label = entry.name or Path(entry.path).name
                if entry.offline:
                    label = f"{label} (offline)"
                action = QAction(label, menu)
                action.setData(entry.path)
                action.triggered.connect(
                    lambda _checked=False, p=entry.path: self._on_open_recent(p)
                )
                menu.addAction(action)
            menu.addSeparator()
            clear_action = QAction("Clear recent projects", menu)
            clear_action.setObjectName("clearRecentAction")
            clear_action.triggered.connect(self._on_clear_recent)
            menu.addAction(clear_action)
        else:
            placeholder = QAction("No recent projects", menu)
            placeholder.setEnabled(False)
            menu.addAction(placeholder)

    def _on_open_recent(self, path: str | Path) -> None:
        """Reopen the recent project at ``path`` — offline entries through the
        store-only offline path, normal entries through the project
        controller — with a toast on a store error."""
        entry = self._recent.entry_for(path)
        if entry is None:
            self._toasts.show_toast(f"Not in recent projects: {path}")
            return
        try:
            if entry.offline:
                self.open_project_offline(entry.path)
            else:
                self._project_controller.open_project(entry.path)
                self.show_view("projects")
        except (ProjectError, ValueError, OSError) as exc:
            self._toasts.show_toast(f"Cannot open project: {exc}")

    def _on_clear_recent(self) -> None:
        """Empty the recent list (the "Clear recent projects" menu item)."""
        self._recent.clear()

    def _on_mode_changed(self, mode: AppMode) -> None:
        """Mode listener (offline-analysis ticket 01): offline -> reveal the
        banner and gate every scope-dependent action (the Status page's
        connection panel + scope toggles, the Observe page's night controls);
        connected -> hide the banner and ungate."""
        offline = mode == AppMode.OFFLINE
        self._offline_banner.setVisible(offline)
        # ui-layout ticket 02: the connection panel lives on the Status page —
        # gate it (and the page's scope panels + preview) there
        status_page = self.view_page("status")
        if isinstance(status_page, StatusView):
            status_page.set_scope_gated(offline)
        observe_page = self.view_page("observe")
        from seestar_controller.qt.observe_view import ObserveView

        if isinstance(observe_page, ObserveView):
            observe_page.set_scope_gated(offline)

    def show_view(self, view_id: str) -> None:
        """Switch the stack to ``view_id`` (sidebar row + pure state follow)."""
        row = self._view_row.get(view_id)
        if row is None:
            raise KeyError(view_id)
        self._sidebar.setCurrentRow(row)

    # -- internals ---------------------------------------------------------------

    def _on_sidebar_changed(self, row: int) -> None:
        item = self._sidebar.item(row)
        if item is None:
            return
        view_id = item.data(Qt.ItemDataRole.UserRole)
        if not view_id:
            # ui-layout ticket 01: a group-header row (Image / Science) —
            # non-selectable, so it carries no view id; a programmatic
            # setCurrentRow on a header must not change the page: restore the
            # current view's row (signals blocked to avoid recursion).
            current_row = self._view_row.get(self._state.current_view_id)
            if current_row is not None and current_row != row:
                self._sidebar.blockSignals(True)
                self._sidebar.setCurrentRow(current_row)
                self._sidebar.blockSignals(False)
            return
        index = self._stack_index.get(view_id)
        if index is not None:
            self._view_stack.setCurrentIndex(index)
        try:
            if self._state.current_view_id != view_id:
                self._state.select_view(view_id)
        except UnknownViewError:
            # a Qt-only navigation entry (qt.views.EXTRA_VIEWS, e.g. the
            # astrometry page, re-homed under Image as "Solve & cross-match"
            # by ui-layout ticket 01): not a pure-layer view id, so the pure
            # state keeps tracking the last pure view
            pass

    def closeEvent(self, event: QCloseEvent) -> None:
        """Capture the window geometry into the pure layer (persisted on save)
        and stop the toast presenter's bus subscription (idempotent)."""
        size: QSize = self.size()
        try:
            self._state.set_window_geometry(width=size.width(), height=size.height())
            self._state.save()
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
