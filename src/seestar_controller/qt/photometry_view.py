"""The Photometry page — the PySide6 port of
:mod:`seestar_controller.ui.views.PhotometryView`'s photometry parts
(pyside6-migration ticket 04: the star picker + suggestions panel + results
panel; pyside6-migration ticket 08: the Variables and Movers tabs).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer or eagerly by
the package ``__init__`` — the pure layer stays toolkit-free and
headless-testable (see ``tests/test_pyside6_boundary.py``).

The page is a :class:`QTabWidget` with one workflow tab at a time (issue 06 —
the Qt counterpart of the GTK ``Adw.ViewStack`` + ``Adw.ViewSwitcher`` over
:data:`PHOTOMETRY_TABS`): **Pick stars** (the
:class:`~seestar_controller.qt.star_picker.StarPickerView` — the project's
stack list + role selector + go-to entry + aperture spins + picks list + Save
picks + catalog-comps panel on the left, the clickable preview with the
aperture overlay + hover sky-coord readout on the right), **Run photometry**
(the :class:`~seestar_controller.qt.results_view.ResultsPanel` — session
chooser + Run + measurements table + mag-vs-jd plot), **Variables** (the
:class:`~seestar_controller.qt.variable_scan_view.VariableScanView` — the
ranked variable-candidate list with the selected candidate's lightcurve +
blink, pyside6-migration ticket 08) and **Movers** (the
:class:`~seestar_controller.qt.mover_overlay_view.MoverOverlayView` — the
annotated overlay/blink view of the session's movers, pyside6-migration
ticket 08).

:class:`PhotometryPage` is driven by the app's shared pure controllers —
``picker_controller`` (the
:class:`~seestar_controller.photometry.picking.PickController` following the
shared ``viewer_controller``), ``suggest_controller`` (the
:class:`~seestar_controller.photometry.suggest.SuggestionController` bound to
the pick controller), ``run_controller`` (the
:class:`~seestar_controller.photometry.run.RunController` bound to the pick
controller), ``mover_controller`` (the
:class:`~seestar_controller.moving_objects.overlay.MoverController`
following the shared viewer controller's project) and ``scan_controller``
(the :class:`~seestar_controller.variable_scan.controller.ScanController`
following the shared viewer controller's project) — passed in via
:func:`seestar_controller.qt.views.build_view`; fresh ones are created when
omitted, so the page also constructs standalone. ``invoke_on_main`` marshals
worker-thread callbacks onto the Qt main thread (a zero-timer WITH the
``QApplication`` as context object —
:func:`seestar_controller.qt.viewer.invoke_on_main`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.enhance.viewer_controller import ViewerController
from seestar_controller.moving_objects import MoverController
from seestar_controller.photometry.picking import PickController
from seestar_controller.photometry.run import RunController
from seestar_controller.photometry.suggest import SuggestionController
from seestar_controller.variable_scan import ScanController

from .mover_overlay_view import MoverOverlayView
from .results_view import ResultsPanel
from .star_picker import NameResolver, StarPickerView
from .variable_scan_view import VariableScanView
from .viewer import invoke_on_main

#: The module-level marshalling helper under a non-shadowed name (the page
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: The page's workflow tabs — ``(tab id, title)``, in tab order. Mirrors
#: ``seestar_controller.ui.views.PHOTOMETRY_TABS`` (the GTK page); defined here
#: because the GTK module is a widget-layer module the pure/qt layers must not
#: import.
PHOTOMETRY_TABS: tuple[tuple[str, str], ...] = (
    ("pick", "Pick stars"),
    ("run", "Run photometry"),
    ("variables", "Variables"),
    ("movers", "Movers"),
)


class PhotometryPage(QWidget):
    """The Photometry page: a tab per workflow — Pick stars (the star picker
    with the catalog-comps panel), Run photometry (the results panel),
    Variables (the variable-scan candidate view) and Movers (the mover
    overlay/blink view).

    ``picker_controller`` is the app's shared
    :class:`~seestar_controller.photometry.picking.PickController` (it follows
    the shared viewer controller's open stack), ``viewer_controller`` the
    shared
    :class:`~seestar_controller.enhance.viewer_controller.ViewerController`,
    ``suggest_controller`` the shared catalog-assist
    :class:`~seestar_controller.photometry.suggest.SuggestionController`,
    ``run_controller`` the shared
    :class:`~seestar_controller.photometry.run.RunController`,
    ``mover_controller`` the shared
    :class:`~seestar_controller.moving_objects.overlay.MoverController` and
    ``scan_controller`` the shared
    :class:`~seestar_controller.variable_scan.controller.ScanController`
    (both following the shared viewer controller's project) — the app window
    passes all of them via
    :func:`seestar_controller.qt.views.build_view`; when omitted, the page
    creates its own following its viewer controller, so it also constructs
    standalone. ``name_resolver`` resolves the go-to entry's object names
    (injectable so tests never touch the network). ``invoke_on_main``
    marshals worker-thread callbacks onto the Qt main thread (default:
    :func:`seestar_controller.qt.viewer.invoke_on_main` — a zero-timer WITH
    the ``QApplication`` as context object).
    """

    #: The pure-layer view id of this page.
    view_id = "photometry"

    def __init__(
        self,
        picker_controller: PickController | None = None,
        viewer_controller: ViewerController | None = None,
        suggest_controller: SuggestionController | None = None,
        run_controller: RunController | None = None,
        mover_controller: MoverController | None = None,
        scan_controller: ScanController | None = None,
        name_resolver: NameResolver | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if viewer_controller is None and picker_controller is not None:
            viewer_controller = picker_controller.viewer_controller
        self._viewer_controller = (
            viewer_controller if viewer_controller is not None else ViewerController()
        )
        self._picker_controller = (
            picker_controller
            if picker_controller is not None
            else PickController(viewer_controller=self._viewer_controller)
        )
        if self._picker_controller.viewer_controller is None:
            self._picker_controller.attach_viewer(self._viewer_controller)
        self._suggest_controller = (
            suggest_controller
            if suggest_controller is not None
            else SuggestionController(picker_controller=self._picker_controller)
        )
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._run_controller = (
            run_controller
            if run_controller is not None
            else RunController(
                picker_controller=self._picker_controller,
                invoke_on_main=self._invoke_on_main,
            )
        )
        # pyside6-migration ticket 08: the shared mover / scan controllers
        # (following the shared viewer controller's project) drive the
        # Movers / Variables tabs
        self._mover_controller = (
            mover_controller
            if mover_controller is not None
            else MoverController(
                viewer_controller=self._viewer_controller,
                invoke_on_main=self._invoke_on_main,
            )
        )
        self._scan_controller = (
            scan_controller
            if scan_controller is not None
            else ScanController(
                viewer_controller=self._viewer_controller,
                invoke_on_main=self._invoke_on_main,
            )
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._tabs = QTabWidget()
        self._picker_widget = StarPickerView(
            picker_controller=self._picker_controller,
            viewer_controller=self._viewer_controller,
            suggest_controller=self._suggest_controller,
            name_resolver=name_resolver,
            invoke_on_main=self._invoke_on_main,
        )
        self._results_panel = ResultsPanel(
            self._run_controller, invoke_on_main=self._invoke_on_main
        )
        self._variable_scan_view = VariableScanView(
            self._scan_controller, invoke_on_main=self._invoke_on_main
        )
        self._mover_overlay = MoverOverlayView(
            self._mover_controller, invoke_on_main=self._invoke_on_main
        )
        pages: dict[str, QWidget] = {
            "pick": self._picker_widget,
            "run": self._results_panel,
            "variables": self._variable_scan_view,
            "movers": self._mover_overlay,
        }
        self._tab_ids: list[str] = []
        for tab_id, title in PHOTOMETRY_TABS:
            self._tabs.addTab(pages[tab_id], title)
            self._tab_ids.append(tab_id)
        # qa-smoke issue 02: the page's natural height (~817 px) is taller
        # than a normal window, so the tab widget lives in a vertical scroll
        # area — the page scrolls at short window heights instead of
        # clipping the current tab's bottom
        self._tabs_scroll = QScrollArea()
        self._tabs_scroll.setObjectName("photometryTabsScroll")
        self._tabs_scroll.setWidgetResizable(True)
        self._tabs_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._tabs_scroll.setWidget(self._tabs)
        layout.addWidget(self._tabs_scroll, stretch=1)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def picker_controller(self) -> PickController:
        """The shared pure-layer pick controller driving this page."""
        return self._picker_controller

    @property
    def viewer_controller(self) -> ViewerController:
        """The shared pure-layer viewer controller backing this page."""
        return self._viewer_controller

    @property
    def suggest_controller(self) -> SuggestionController:
        """The shared catalog-assist controller driving the suggestions panel."""
        return self._suggest_controller

    @property
    def run_controller(self) -> RunController:
        """The shared run + results controller driving the results panel."""
        return self._run_controller

    @property
    def mover_controller(self) -> MoverController:
        """The shared mover controller driving the Movers tab (pyside6-migration
        ticket 08)."""
        return self._mover_controller

    @property
    def scan_controller(self) -> ScanController:
        """The shared scan controller driving the Variables tab
        (pyside6-migration ticket 08)."""
        return self._scan_controller

    @property
    def variable_scan_view(self) -> VariableScanView:
        """The "Variables" tab widget (pyside6-migration ticket 08)."""
        return self._variable_scan_view

    @property
    def mover_overlay(self) -> MoverOverlayView:
        """The "Movers" tab widget (pyside6-migration ticket 08)."""
        return self._mover_overlay

    @property
    def tab_widget(self) -> QTabWidget:
        """The workflow tab widget."""
        return self._tabs

    @property
    def tabs_scroll(self) -> QScrollArea:
        """The scroll area wrapping the tab widget (qa-smoke issue 02: the
        page is taller than a normal window, so it scrolls)."""
        return self._tabs_scroll

    @property
    def picker_widget(self) -> StarPickerView:
        """The "Pick stars" tab widget."""
        return self._picker_widget

    @property
    def results_panel(self) -> ResultsPanel:
        """The "Run photometry" tab widget."""
        return self._results_panel

    @property
    def save_button(self):
        """The picker's Save picks button."""
        return self._picker_widget.save_button

    def select_tab(self, tab_id: str) -> None:
        """Switch to the workflow tab ``tab_id`` (one of
        :data:`PHOTOMETRY_TABS`' ids)."""
        self._tabs.setCurrentIndex(self._tab_ids.index(tab_id))
