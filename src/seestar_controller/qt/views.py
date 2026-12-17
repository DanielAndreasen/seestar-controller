"""View widgets for the PySide6 shell — the WIDGET layer of the qt package
(pyside6-migration ticket 01).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.state`) or eagerly by the package ``__init__``
— the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

MVP scope: the **Observe** page carries the real content (the ported
:class:`~seestar_controller.qt.observe_view.ObserveView` — queue editor +
night controls on the left, live preview + progress on the right — driven
by the app's shared
:class:`~seestar_controller.observing.observe_controller.ObserveController`
and
:class:`~seestar_controller.observing.queue_controller.PlanQueueController`,
both passed in via :func:`build_view`; fresh controllers are created when
omitted, so the view also constructs standalone). The **Enhance** page is
ported too (pyside6-migration ticket 03 —
:class:`~seestar_controller.qt.enhance_view.EnhancePage`: the frame list +
per-op sliders | before/after preview + persistence buttons, driven by the
shared pure viewer / editor controllers passed in via :func:`build_view`;
ui-layout ticket 05 slimmed it to the viewer + editor only — the solve
panel and the cross-match overlay moved to the Solve & cross-match page).
The **Photometry** page is ported too (pyside6-migration ticket 04 —
:class:`~seestar_controller.qt.photometry_view.PhotometryPage`: the "Pick
stars" tab with the star picker + catalog-comps panel and the "Run
photometry" tab with the results panel, driven by the shared pure
viewer / pick / suggest / run controllers passed in via :func:`build_view`;
pyside6-migration ticket 08 ports its "Variables" tab (the
:class:`~seestar_controller.qt.variable_scan_view.VariableScanView`),
driven by the shared pure scan controller; its "Movers" tab (the
:class:`~seestar_controller.qt.mover_overlay_view.MoverOverlayView`, driven
by the shared pure mover controller) moved to the **Science ▸ Astrometry**
page in ui-layout ticket 07
(:class:`~seestar_controller.qt.movers_view.MoversPage`).
The **Solve & cross-match** page (the re-homed Astrometry page, ui-layout
ticket 05) is ported too (pyside6-migration ticket 05 —
:class:`~seestar_controller.qt.astrometry_view.AstrometryPage`: the frame
list + the solve controls (the ticket-03 solve panel) + the annotated-image
canvas with the WCS overlay + the cross-match overlay panel
(pyside6-migration ticket 08 —
:class:`~seestar_controller.qt.gaia_overlay_view.CrossmatchOverlayView`,
moved here from the Enhance page by ui-layout ticket 05), driven by the
shared pure solve / crossmatch / viewer controllers passed in via
:func:`build_view`). The **Lightcurve** page is ported too
(pyside6-migration ticket 06 —
:class:`~seestar_controller.qt.lightcurve_view.LightcurvePage`: the
mag-vs-JD plot + per-frame table with outlier flagging plus the
periodogram/folded-lightcurve panel of
:class:`~seestar_controller.qt.period_view.PeriodView`, driven by the shared
pure analysis controllers passed in via :func:`build_view`), and carries
the **session-quality section** at its bottom (pyside6-migration ticket 07
— :class:`~seestar_controller.qt.quality_view.SessionQualityView`: the
per-frame quality table + summary card + FWHM / background / airmass trend
plots, driven by the shared pure
:class:`~seestar_controller.frame_quality.trends.QualityController` passed
in via :func:`build_view`). The **H-R diagram** page is ported too
(pyside6-migration ticket 09 —
:class:`~seestar_controller.qt.hr_diagram_view.HrDiagramView`: the CMD / H-R
diagram pages of the selected cross-matched stack (pure-rendered PNGs on
matplotlib canvases, isochrone overlay, zoom/pan, click-to-highlight) next to
the stack image with the cross-match markers, driven by the shared pure
:class:`~seestar_controller.hr_diagram.HrDiagramController` passed in via
:func:`build_view`). The **Observe** page also carries the ported
night-timeline view and drift plot now (pyside6-migration ticket 10 —
:class:`~seestar_controller.qt.visibility_view.VisibilityView` below the
two-pane observe widget, reading the site from the app state's live settings
with an ``on_open_settings`` hook for the unset-site placeholder, and
:class:`~seestar_controller.qt.astrometry_view.DriftPlotView` driven by the
shared pure
:class:`~seestar_controller.astrometry.controller.DriftController`, both
passed in via :func:`build_view`), plus the **finding-chart panel**
(ui-layout ticket 03 —
:class:`~seestar_controller.qt.finding_chart_view.FindingChartView`: a field
image around the selected resolved queue target for pointing confirmation,
reusing the existing resolve/catalog path via the injectable ``star_lookup``,
defaulting to the catalog facade's cached cone search). The **Projects** page is ported too (pyside6-migration ticket 12 —
:class:`~seestar_controller.qt.projects_view.ProjectsView`: the
current-project banner + project list + new-project area + the stored-data
browser, driven by the shared pure
:class:`~seestar_controller.ui.project_controller.ProjectController` passed
in via :func:`build_view`).

The Qt shell's navigation registry is :data:`NAVIGATION` — a GROUPED
structure (ui-layout ticket 01): top-level views plus :class:`NavGroup`
headers (Image, Science), in sidebar order — Status, Projects, Plan, Image ▸
(Stacking, Solve & cross-match, Enhance), Science ▸ (Photometry, Lightcurve,
Astrometry, H-R diagram). Existing pure-layer view ids stay stable where a
page is re-homed (observe -> "Plan", astrometry -> Image "Solve &
cross-match", enhance -> Image "Enhance"); new ids only for the genuinely
new pages (status, stacking, movers — status got its real page in
ui-layout ticket 02, stacking in ticket 04, movers in ticket 07: the
Science ▸ Astrometry page hosting the Movers overlay moved out of the
Photometry page).
:data:`QT_VIEWS` is :data:`NAVIGATION` flattened
(group headers excluded — one sidebar row + one stack page per view), with
the Qt-only :data:`EXTRA_VIEWS` (the astrometry page, which has no pure-layer
view id) among them; :func:`qt_view_by_id` validates against them and raises
:class:`~seestar_controller.ui.state.UnknownViewError` for anything else.

:func:`build_view` is the factory the app window uses — the Qt counterpart
of ``seestar_controller.ui.views.build_view``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from seestar_controller.analysis.fold import PeriodController
from seestar_controller.analysis.lightcurve import LightcurveController
from seestar_controller.astrometry.controller import DriftController, SolveController
from seestar_controller.enhance.editor_controller import EditorController
from seestar_controller.enhance.viewer_controller import ViewerController
from seestar_controller.frame_quality import QualityController
from seestar_controller.gaia.overlay import CrossmatchController
from seestar_controller.hr_diagram import HrDiagramController
from seestar_controller.moving_objects import MoverController
from seestar_controller.observing.observe_controller import ObserveController
from seestar_controller.observing.queue_controller import PlanQueueController
from seestar_controller.photometry.picking import PickController
from seestar_controller.photometry.run import RunController
from seestar_controller.photometry.suggest import SuggestionController
from seestar_controller.ui.project_controller import ProjectController
from seestar_controller.ui.state import (
    VIEW_IDS,
    AppState,
    UnknownViewError,
    View,
    view_by_id,
)
from seestar_controller.variable_scan import ScanController

from .astrometry_view import AstrometryPage, DriftPlotView
from .enhance_view import EnhancePage
from .finding_chart_view import FindingChartView
from .hr_diagram_view import HrDiagramView
from .lightcurve_view import LightcurvePage
from .movers_view import MoversPage
from .observe_view import ObserveView
from .photometry_view import PhotometryPage
from .projects_view import ProjectsView
from .stacking_view import StackingView
from .status_view import StatusView
from .visibility_view import VisibilityView

#: Minimum content height of a page (pixels) — pages scroll instead of
#: demanding their full natural height.
PAGE_MIN_CONTENT_HEIGHT = 200

@dataclass(frozen=True)
class NavGroup:
    """A sidebar group (ui-layout ticket 01): a non-selectable header
    ``label`` plus its ``views``. The window renders the header as a disabled
    sidebar row and each view as a selectable row below it."""

    label: str
    views: tuple[View, ...]


#: The Qt shell's GROUPED navigation registry, in sidebar order (ui-layout
#: ticket 01): top-level views and :class:`NavGroup` headers — Status,
#: Projects, Plan, Image ▸ (Stacking, Solve & cross-match, Enhance), Science
#: ▸ (Photometry, Lightcurve, Astrometry, H-R diagram). Existing pure-layer
#: view ids stay STABLE where a page is re-homed/relabelled — ``observe``
#: becomes "Plan", ``astrometry`` moves under Image as "Solve & cross-match",
#: ``enhance`` moves under Image as "Enhance"; new ids only for the
#: genuinely new pages (``status``, ``stacking`` and ``movers`` all have
#: their real pages now — tickets 02, 04 and 07; ``movers`` is the Science
#: ▸ Astrometry page hosting the Movers overlay moved out of the Photometry
#: page in ticket 07).
NAVIGATION: tuple[View | NavGroup, ...] = (
    view_by_id("status"),  # Status (new page)
    view_by_id("projects"),  # Projects
    View("observe", "Plan"),  # re-homed/relabeled — the id stays "observe"
    NavGroup(
        "Image",
        (
            view_by_id("stacking"),  # Stacking (real page since ui-layout ticket 04)
            View("astrometry", "Solve & cross-match"),  # re-homed, id stable
            View("enhance", "Enhance"),  # re-homed under Image, id stable
        ),
    ),
    NavGroup(
        "Science",
        (
            view_by_id("photometry"),
            view_by_id("lightcurve"),
            view_by_id("movers"),  # Astrometry (new id; the Movers overlay
            # moved here from the Photometry page in ticket 07)
            view_by_id("hr-diagram"),
        ),
    ),
)


def _flatten_navigation(
    navigation: tuple[View | NavGroup, ...] = NAVIGATION,
) -> tuple[View, ...]:
    """Flatten :data:`NAVIGATION` to its views, in sidebar order (group
    headers excluded) — one sidebar row + one stack page per view."""
    views: list[View] = []
    for node in navigation:
        if isinstance(node, NavGroup):
            views.extend(node.views)
        else:
            views.append(node)
    return tuple(views)


#: The Qt shell's navigation entries, flattened in sidebar order (group
#: headers excluded).
QT_VIEWS: tuple[View, ...] = _flatten_navigation()

#: The Qt shell's view ids, in sidebar order.
QT_VIEW_IDS: tuple[str, ...] = tuple(view.id for view in QT_VIEWS)

#: Qt-shell navigation entries beyond the pure-layer
#: :data:`~seestar_controller.ui.state.VIEWS` — pages that have no pure-layer
#: view id (these ids are valid for :func:`build_view` / the window's sidebar
#: but not for :meth:`~seestar_controller.ui.state.AppState.select_view`,
#: which keeps tracking the pure views only).
#: pyside6-migration ticket 05: the standalone astrometry page — re-homed
#: under Image as "Solve & cross-match" by ui-layout ticket 01. (The other
#: new ui-layout ids — ``status``, ``stacking``, ``movers`` — ARE pure-layer
#: view ids, so they never appear here.)
EXTRA_VIEWS: tuple[View, ...] = tuple(v for v in QT_VIEWS if v.id not in VIEW_IDS)


def qt_view_by_id(view_id: Any) -> View:
    """Look up a Qt-shell :class:`View` by id (the pure-layer views plus
    :data:`EXTRA_VIEWS`); raises
    :class:`~seestar_controller.ui.state.UnknownViewError`."""
    for view in QT_VIEWS:
        if view.id == view_id:
            return view
    raise UnknownViewError(
        f"unknown view {view_id!r} — valid views are {', '.join(QT_VIEW_IDS)}"
    )


class PlaceholderView(QWidget):
    """A placeholder page for a view whose content has not landed yet: a
    centered note naming the view. ui-layout ticket 01: the genuinely new
    navigation ids started as placeholders here — ``status`` got its real
    page in ticket 02, ``stacking`` in ticket 04 and ``movers`` (the
    Science ▸ Astrometry page) in ticket 07, so no registry entry is a
    placeholder anymore; the class remains as the fallback for future ids."""

    def __init__(self, view_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._view_id = view_id
        try:
            title = qt_view_by_id(view_id).title
        except UnknownViewError:
            title = view_id
        layout = QVBoxLayout(self)
        label = QLabel(
            f"{title}\n\nThis page is a placeholder — its content lands in a later ticket."
        )
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setStyleSheet("color: #9a9996;")
        layout.addWidget(label)

    @property
    def view_id(self) -> str:
        """The pure-layer view id of this page."""
        return self._view_id


class QtStatusPage(StatusView):
    """The Status page: the connection panel (moved off the toolbar) + live
    preview + scope toggles/telemetry + weather + the read-only plan/queue
    preview (ui-layout ticket 02), with the pure-layer view id ``"status"``
    so the window can treat every page uniformly."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._view_id = "status"

    @property
    def view_id(self) -> str:
        return self._view_id


class QtObservePage(ObserveView):
    """The Plan page (the re-homed Observe page, ui-layout ticket 03): the
    ported two-pane Observe view plus its pure-layer view id, so the window
    can treat every page uniformly — and, pyside6-migration ticket 10, the
    ported night-timeline view
    (:class:`~seestar_controller.qt.visibility_view.VisibilityView`) and drift
    plot (:class:`~seestar_controller.qt.astrometry_view.DriftPlotView`)
    below it, plus (ui-layout ticket 03) the finding-chart panel
    (:class:`~seestar_controller.qt.finding_chart_view.FindingChartView`)
    between them.

    - ``drift_controller`` — the app's shared pure
      :class:`~seestar_controller.astrometry.controller.DriftController`
      (following the shared viewer controller); a fresh one is created when
      omitted, so the page also constructs standalone;
    - ``star_lookup`` — the finding chart's injectable field-star lookup
      (default: the catalog facade's cached cone search — the existing
      resolve/catalog path; tests inject a fake, no network);
    - ``app_state`` — the app's shared
      :class:`~seestar_controller.ui.state.AppState`; the timeline view reads
      the observing site from its live ``settings`` (a default ``AppState()``
      is created when omitted — it only resolves the settings path, no file
      I/O), and the Observe view's weather poll (weather-logging ticket 01)
      reads the DEFAULT location's coordinates from the same live
      ``settings`` (passed down as ``settings=lambda: state.settings``);
    - ``on_open_settings`` — an optional zero-arg callback forwarded to the
      timeline view's unset-site **Open Settings** button (the app window
      passes its ``open_settings`` method, so the button opens the settings
      dialog where the Locations section lives).
    """

    def __init__(
        self,
        observe_controller: ObserveController,
        *,
        queue_controller: PlanQueueController | None = None,
        project: Any = None,
        drift_controller: DriftController | None = None,
        star_lookup: Any = None,
        app_state: AppState | None = None,
        on_open_settings: Any = None,
        invoke_on_main: Any = None,
        **kwargs: Any,
    ) -> None:
        self._drift_controller = (
            drift_controller if drift_controller is not None else DriftController()
        )
        state = app_state if app_state is not None else AppState()
        queue = (
            queue_controller
            if queue_controller is not None
            else observe_controller.queue_controller
        )
        self._visibility_view = VisibilityView(
            queue,
            settings=lambda: state.settings,
            on_open_settings=on_open_settings,
            invoke_on_main=invoke_on_main,
        )
        # ui-layout ticket 03: the finding-chart panel — a field image around
        # the selected resolved queue target, reusing the existing
        # resolve/catalog path (star_lookup defaults to the catalog facade's
        # cached cone search)
        finding_kwargs: dict[str, Any] = {}
        if star_lookup is not None:
            finding_kwargs["star_lookup"] = star_lookup
        if invoke_on_main is not None:
            finding_kwargs["invoke_on_main"] = invoke_on_main
        self._finding_chart = FindingChartView(queue, **finding_kwargs)
        self._drift_plot = DriftPlotView(
            self._drift_controller, invoke_on_main=invoke_on_main
        )
        super().__init__(
            observe_controller,
            queue_controller=queue_controller,
            project=project,
            sections=(self._visibility_view, self._finding_chart, self._drift_plot),
            invoke_on_main=invoke_on_main,
            # weather-logging ticket 01: the Observe view's weather poll
            # resolves the default location from the live settings
            settings=lambda: state.settings,
            **kwargs,
        )
        self._view_id = "observe"

    @property
    def view_id(self) -> str:
        return self._view_id

    @property
    def visibility_view(self) -> VisibilityView:
        """The night-timeline section (pyside6-migration ticket 10)."""
        return self._visibility_view

    @property
    def finding_chart(self) -> FindingChartView:
        """The finding-chart section (ui-layout ticket 03) — the field image
        around the selected resolved queue target."""
        return self._finding_chart

    @property
    def drift_controller(self) -> DriftController:
        """The shared drift controller driving this page's drift plot."""
        return self._drift_controller

    @property
    def drift_plot(self) -> DriftPlotView:
        """The drift-plot section (pyside6-migration ticket 10)."""
        return self._drift_plot


class QtEnhancePage(EnhancePage):
    """The Image ▸ Enhance page: the ported enhance editor (viewer +
    editor only since ui-layout ticket 05 — the solve panel and the
    cross-match overlay live on the Image ▸ "Solve & cross-match" page;
    the pure-layer view id ``"enhance"`` is :attr:`EnhancePage.view_id`), so
    the window can treat every page uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class QtPhotometryPage(PhotometryPage):
    """The Photometry page: the ported star picker + results panel (the
    pure-layer view id ``"photometry"`` is :attr:`PhotometryPage.view_id`),
    so the window can treat every page uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class QtAstrometryPage(AstrometryPage):
    """The Image ▸ "Solve & cross-match" page (ui-layout ticket 05): the
    ported solve controls + annotated-image canvas PLUS the Gaia
    cross-match overlay (moved here from the Enhance page) + the frame list
    (stacks and subs) — the Qt-shell view id ``"astrometry"`` is
    :attr:`AstrometryPage.view_id`, so the window can treat every page
    uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class QtLightcurvePage(LightcurvePage):
    """The Lightcurve page: the ported lightcurve plot + per-frame table and
    the period-analysis panel (the pure-layer view id ``"lightcurve"`` is
    :attr:`LightcurvePage.view_id`), so the window can treat every page
    uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class QtHrDiagramPage(HrDiagramView):
    """The H-R diagram page: the ported CMD/H-R diagram + stack image (the
    pure-layer view id ``"hr-diagram"`` is :attr:`HrDiagramView.view_id`), so
    the window can treat every page uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class QtProjectsPage(ProjectsView):
    """The Projects page: the ported project list + stored-data browser (the
    pure-layer view id ``"projects"`` is :attr:`ProjectsView.view_id`), so
    the window can treat every page uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class QtStackingPage(StackingView):
    """The Image ▸ Stacking page (ui-layout ticket 04): the ported
    per-session **Stack subs** / **Stitch mosaic** actions moved out of the
    Projects page (the pure-layer view id ``"stacking"`` is
    :attr:`StackingView.view_id`), so the window can treat every page
    uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class QtMoversPage(MoversPage):
    """The Science ▸ Astrometry page (ui-layout ticket 07): the Movers
    overlay moved out of the Photometry page —
    :class:`~seestar_controller.qt.movers_view.MoversPage` hosting the
    :class:`~seestar_controller.qt.mover_overlay_view.MoverOverlayView`,
    driven by the shared mover controller following the shared viewer
    controller (the pure-layer view id ``"movers"`` is
    :attr:`MoversPage.view_id`), so the window can treat every page
    uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


def build_view(
    view_id: str,
    *,
    connection_controller: Any = None,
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
    star_lookup: Any = None,
    on_open_settings: Any = None,
    show_toast: Any = None,
    project: Any = None,
    app_state: AppState | None = None,
    invoke_on_main: Any = None,
    project_controller: ProjectController | None = None,
    show_view: Any = None,
) -> QWidget:
    """Construct the widget for ``view_id``.

    Raises :class:`~seestar_controller.ui.state.UnknownViewError` for an id
    neither in the pure-layer view list nor in :data:`EXTRA_VIEWS` (see
    :func:`qt_view_by_id`). The genuinely new ui-layout id ``movers`` builds
    the real Science ▸ Astrometry page (ui-layout ticket 07: the Movers
    overlay moved out of the Photometry page onto it);
    ``status`` builds the real Status page (ui-layout ticket 02: the
    connection panel + live preview + scope toggles/telemetry + weather +
    read-only queue preview, moved off the toolbar/Observe page) and
    ``stacking`` builds the real Image ▸ Stacking page (ui-layout ticket
    04: the per-session Stack subs / Stitch mosaic actions moved out of the
    Projects page).
    ``connection_controller`` / ``queue_controller`` /
    ``observe_controller`` / ``project`` are forwarded to the Observe page
    (fresh controllers are created when omitted, so the page also constructs
    standalone — see the standalone fallback below for what ``app_state``
    defaults to). ``viewer_controller`` / ``editor_controller`` are
    forwarded to the Enhance page (pyside6-migration ticket 03 — fresh
    controllers are created when omitted, so the page also constructs
    standalone; ui-layout ticket 05: the Enhance page is the viewer + editor
    only — its former solve panel and cross-match overlay moved to the
    "astrometry" page below); ``picker_controller`` / ``viewer_controller`` /
    ``suggest_controller`` / ``run_controller`` / ``scan_controller`` are forwarded to the
    Photometry page (pyside6-migration ticket 04 — fresh controllers are
    created when omitted, following the page's own viewer controller, so the
    page also constructs standalone; pyside6-migration ticket 08 added the
    Variables tab's ``scan_controller``); ``mover_controller`` /
    ``viewer_controller`` / ``show_view`` are forwarded to the Science ▸
    Astrometry page (ui-layout ticket 07 — the page hosting the Movers
    overlay, moved out of the Photometry page:
    :class:`~seestar_controller.qt.movers_view.MoversPage` embedding the
    :class:`~seestar_controller.qt.mover_overlay_view.MoverOverlayView`
    of pyside6-migration ticket 08, driven by the shared pure mover
    controller following the shared viewer controller); ``viewer_controller`` /
    ``solve_controller`` / ``crossmatch_controller`` / ``show_toast`` are
    forwarded to the Image ▸ "Solve & cross-match" page (the re-homed
    Astrometry page — pyside6-migration ticket 05 plus ui-layout ticket 05:
    the page combines the solve panel + the annotated WCS canvas with the
    Gaia cross-match overlay over the shared frame list, so stacks AND subs
    can be solved and cross-matched from this one page — fresh controllers
    following a fresh viewer controller are created when omitted, so the
    page also constructs standalone); ``lightcurve_controller`` /
    ``period_controller`` are forwarded to the Lightcurve page
    (pyside6-migration ticket 06 — a fresh period controller bound to a fresh
    lightcurve controller is created when omitted, so the page also
    constructs standalone); ``quality_controller`` is forwarded to the
    Lightcurve page's session-quality section (pyside6-migration ticket 07 —
    a fresh quality controller following the lightcurve controller's viewer
    controller is created when omitted); ``hr_diagram_controller`` is
    forwarded to the H-R diagram page (pyside6-migration ticket 09 — a fresh
    controller is created when omitted, so the page also constructs
    standalone; ``show_view`` is forwarded to it too, hr-workflow ticket 01 —
    the page's "Go to Stacking" empty-state button, retargeted from Projects
    in ui-layout ticket 06); ``drift_controller`` /
    ``app_state`` / ``on_open_settings``
    are forwarded to the Observe (Plan) page's ticket-10 sections (the night-timeline
    view reads the observing site from ``app_state``'s live settings and
    forwards ``on_open_settings`` to its unset-site Open Settings button; the
    drift plot is driven by ``drift_controller`` — a fresh one is created when
    omitted, so the page also constructs standalone); ui-layout ticket 03 adds
    ``star_lookup`` — the Plan page's finding-chart panel's injectable
    field-star lookup (default: the catalog facade's cached cone search, the
    existing resolve/catalog path; tests inject a fake, no network);
    ``invoke_on_main`` is
    bound to the
    controllers and widgets that marshal worker-thread results onto the main
    thread (the app passes its zero-timer
    :func:`seestar_controller.qt.app.invoke_on_main`).

    ``connection_controller`` / ``queue_controller`` /
    ``observe_controller`` / ``project`` / ``app_state`` / ``show_toast`` /
    ``invoke_on_main`` are forwarded to the Status page (its scope-toggle
    RPC errors go through ``show_toast``, the window's toast presenter;
    ui-layout ticket
    02 — ``connection_controller`` defaults to the observe controller's
    connection; when ``observe_controller`` is omitted the same standalone
    fallback as the Observe page builds one over ``app_state``, and the
    ``app_state``'s live settings are passed down as the weather panel's
    ``settings`` callable, like the Observe page's weather poll).

    ``project_controller`` / ``show_view`` are forwarded to the Projects
    page (pyside6-migration ticket 12 — a fresh
    :class:`~seestar_controller.ui.project_controller.ProjectController` over
    a default ``AppState`` is created when omitted, so the page also
    constructs standalone; ``show_view`` is the app window's view switch,
    called with ``"enhance"`` after a stored-data frame row opened a frame in
    the shared viewer controller). ui-layout ticket 04 forwards the same
    ``project_controller`` / ``observe_controller`` / ``viewer_controller`` /
    ``show_view`` / ``invoke_on_main`` to the Image ▸ Stacking page (a fresh
    project controller over a default ``AppState`` is created when
    ``project_controller`` is omitted, so the page also constructs
    standalone; ``show_view`` is called with ``"enhance"`` after a stitch
    opened the mosaic in the shared viewer controller; the Stack subs /
    Stitch mosaic actions moved here out of the Projects page).

    Standalone fallback: when ``observe_controller`` is omitted, one is
    built over ``app_state`` — or, when that is omitted too, a default
    ``AppState()``. Note the default constructor only *resolves* the
    standard settings path (``SEESTAR_SETTINGS_PATH`` >
    ``~/.config/seestar-controller/settings.json``); the page itself never
    reads or writes that file. Pass an explicit ``app_state`` (e.g. one
    rooted in a tmp dir) to keep even the path resolution out of the real
    config dir.
    """
    qt_view_by_id(view_id)  # raises UnknownViewError for an unknown id
    if view_id == "status":
        # ui-layout ticket 02: the Status page — the connection panel (moved
        # off the window toolbar) + the live preview + scope toggles /
        # telemetry + weather (the panels moved off the Observe page) + a
        # read-only plan/queue preview, all driven by the shared controllers
        if observe_controller is None:
            from seestar_controller.ui.connection import ConnectionController
            from seestar_controller.ui.settings import SettingsController

            # standalone: default AppState() only resolves the default config
            # path (no file I/O) — documented above; pass app_state to avoid
            state = app_state if app_state is not None else AppState()
            connection = ConnectionController(SettingsController(state))
            observe_controller = ObserveController(
                connection,
                queue_controller if queue_controller is not None else PlanQueueController(),
                invoke_on_main=invoke_on_main,
            )
        if connection_controller is None:
            connection_controller = observe_controller.connection
        state = app_state if app_state is not None else AppState()
        return QtStatusPage(
            connection_controller,
            observe_controller,
            queue_controller=queue_controller,
            project=project,
            settings=lambda: state.settings,
            show_toast=show_toast,
            invoke_on_main=invoke_on_main,
        )
    if view_id == "observe":
        # ui-layout ticket 03: the Plan page is the re-homed Observe page —
        # queue editor + resolve + night controls + session log, with the
        # visibility timeline, the finding-chart panel (ui-layout ticket
        # 03's new feature: a field image around a resolved queue target via
        # the existing resolve/catalog path — ``star_lookup`` is injectable,
        # defaulting to the catalog facade's cached cone search) and the drift
        # plot as its sections
        kwargs: dict[str, Any] = {}
        if queue_controller is not None:
            kwargs["queue_controller"] = queue_controller
        if star_lookup is not None:
            kwargs["star_lookup"] = star_lookup
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        if observe_controller is None:
            from seestar_controller.ui.connection import ConnectionController
            from seestar_controller.ui.settings import SettingsController

            # standalone: default AppState() only resolves the default config
            # path (no file I/O) — documented above; pass app_state to avoid
            state = app_state if app_state is not None else AppState()
            connection = ConnectionController(SettingsController(state))
            observe_controller = ObserveController(
                connection,
                queue_controller if queue_controller is not None else PlanQueueController(),
                invoke_on_main=invoke_on_main,
            )
        return QtObservePage(
            observe_controller,
            project=project,
            drift_controller=drift_controller,
            app_state=app_state,
            on_open_settings=on_open_settings,
            **kwargs,
        )
    if view_id == "enhance":
        # ui-layout ticket 05: the Enhance page is the viewer + editor only —
        # the solve panel and the cross-match overlay moved to the Image ▸
        # "Solve & cross-match" page (the "astrometry" branch below)
        kwargs = {}
        if viewer_controller is not None:
            kwargs["viewer_controller"] = viewer_controller
        if editor_controller is not None:
            kwargs["editor_controller"] = editor_controller
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtEnhancePage(**kwargs)
    if view_id == "photometry":
        # ui-layout ticket 07: the Movers tab is gone from this page — the
        # mover controller is forwarded to the Science ▸ Astrometry page
        # (the "movers" branch below)
        kwargs = {}
        if viewer_controller is not None:
            kwargs["viewer_controller"] = viewer_controller
        if picker_controller is not None:
            kwargs["picker_controller"] = picker_controller
        if suggest_controller is not None:
            kwargs["suggest_controller"] = suggest_controller
        if run_controller is not None:
            kwargs["run_controller"] = run_controller
        if scan_controller is not None:
            kwargs["scan_controller"] = scan_controller
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtPhotometryPage(**kwargs)
    if view_id == "movers":
        # ui-layout ticket 07: the Science ▸ Astrometry page — the real
        # page hosting the Movers overlay (moved out of the Photometry page),
        # driven by the shared mover controller following the shared viewer
        # controller (fresh ones are created when omitted, so the page also
        # constructs standalone); ``show_view`` is the window's view switch
        kwargs = {}
        if mover_controller is not None:
            kwargs["mover_controller"] = mover_controller
        if viewer_controller is not None:
            kwargs["viewer_controller"] = viewer_controller
        if show_view is not None:
            kwargs["show_view"] = show_view
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtMoversPage(**kwargs)
    if view_id == "astrometry":
        # ui-layout ticket 05: the Image ▸ "Solve & cross-match" page — the
        # solve panel + the annotated WCS canvas + the Gaia cross-match
        # overlay (moved here from the Enhance page) over the shared frame
        # list, so stacks AND subs can be solved and cross-matched from
        # this one page
        kwargs = {}
        if viewer_controller is not None:
            kwargs["viewer_controller"] = viewer_controller
        if solve_controller is not None:
            kwargs["solve_controller"] = solve_controller
        if crossmatch_controller is not None:
            kwargs["crossmatch_controller"] = crossmatch_controller
        if show_toast is not None:
            kwargs["show_toast"] = show_toast
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtAstrometryPage(**kwargs)
    if view_id == "lightcurve":
        kwargs = {}
        if lightcurve_controller is not None:
            kwargs["lightcurve_controller"] = lightcurve_controller
        if period_controller is not None:
            kwargs["period_controller"] = period_controller
        if quality_controller is not None:
            kwargs["quality_controller"] = quality_controller
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtLightcurvePage(**kwargs)
    if view_id == "hr-diagram":
        kwargs = {}
        if hr_diagram_controller is not None:
            kwargs["hr_diagram_controller"] = hr_diagram_controller
        if show_view is not None:
            # the page's "Go to Stacking" empty-state button switches the
            # window's view (hr-workflow ticket 01; ui-layout ticket 06
            # retargeted it from "Go to Projects")
            kwargs["show_view"] = show_view
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtHrDiagramPage(**kwargs)
    if view_id == "projects":
        kwargs = {}
        if project_controller is not None:
            kwargs["project_controller"] = project_controller
        if observe_controller is not None:
            kwargs["observe_controller"] = observe_controller
        if viewer_controller is not None:
            kwargs["viewer_controller"] = viewer_controller
        if show_view is not None:
            kwargs["show_view"] = show_view
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtProjectsPage(**kwargs)
    if view_id == "stacking":
        # ui-layout ticket 04: the Image ▸ Stacking page — the per-session
        # Stack subs / Stitch mosaic actions moved out of the Projects page,
        # driven by the shared project controller (a fresh one over a
        # default AppState when omitted, so the page constructs standalone)
        kwargs = {}
        if project_controller is not None:
            kwargs["project_controller"] = project_controller
        if observe_controller is not None:
            kwargs["observe_controller"] = observe_controller
        if viewer_controller is not None:
            kwargs["viewer_controller"] = viewer_controller
        if show_view is not None:
            kwargs["show_view"] = show_view
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtStackingPage(**kwargs)
    return PlaceholderView(view_id)
