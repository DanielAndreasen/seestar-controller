"""The Photometry page — the PySide6 port of
:mod:`seestar_controller.ui.views.PhotometryView`'s photometry parts
(pyside6-migration ticket 04: the star picker + suggestions panel + results
panel; the Variables / Movers tabs are ported by the follow-up tickets 06 /
08 and stay placeholder pages here).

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
aperture overlay + hover sky-coord readout on the right) and **Run
photometry** (the :class:`~seestar_controller.qt.results_view.ResultsPanel` —
session chooser + Run + measurements table + mag-vs-jd plot). **Variables**
and **Movers** are placeholder pages until their migration tickets port them.

:class:`PhotometryPage` is driven by the app's shared pure controllers —
``picker_controller`` (the
:class:`~seestar_controller.photometry.picking.PickController` following the
shared ``viewer_controller``), ``suggest_controller`` (the
:class:`~seestar_controller.photometry.suggest.SuggestionController` bound to
the pick controller), and ``run_controller`` (the
:class:`~seestar_controller.photometry.run.RunController` bound to the pick
controller) — passed in via :func:`seestar_controller.qt.views.build_view`;
fresh ones are created when omitted, so the page also constructs standalone.
``invoke_on_main`` marshals worker-thread callbacks onto the Qt main thread
(a zero-timer WITH the ``QApplication`` as context object —
:func:`seestar_controller.qt.viewer.invoke_on_main`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.enhance.viewer_controller import ViewerController
from seestar_controller.photometry.picking import PickController
from seestar_controller.photometry.run import RunController
from seestar_controller.photometry.suggest import SuggestionController

from .results_view import ResultsPanel
from .star_picker import NameResolver, StarPickerView
from .viewer import invoke_on_main

#: The module-level marshalling helper under a non-shadowed name (the page
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: The page's workflow tabs — ``(tab id, title)``, in tab order. Mirrors
#: ``seestar_controller.ui.views.PHOTOMETRY_TABS`` (the GTK page) until the
#: follow-up tickets port the Variables / Movers widgets; defined here because
#: the GTK module is a widget-layer module the pure/qt layers must not import.
PHOTOMETRY_TABS: tuple[tuple[str, str], ...] = (
    ("pick", "Pick stars"),
    ("run", "Run photometry"),
    ("variables", "Variables"),
    ("movers", "Movers"),
)


class PhotometryPage(QWidget):
    """The Photometry page: a tab per workflow — Pick stars (the star picker
    with the catalog-comps panel) and Run photometry (the results panel) are
    real; Variables / Movers are placeholders until their follow-up tickets.

    ``picker_controller`` is the app's shared
    :class:`~seestar_controller.photometry.picking.PickController` (it follows
    the shared viewer controller's open stack), ``viewer_controller`` the
    shared
    :class:`~seestar_controller.enhance.viewer_controller.ViewerController`,
    ``suggest_controller`` the shared catalog-assist
    :class:`~seestar_controller.photometry.suggest.SuggestionController`, and
    ``run_controller`` the shared
    :class:`~seestar_controller.photometry.run.RunController` — the app window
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
        pages: dict[str, QWidget] = {
            "pick": self._picker_widget,
            "run": self._results_panel,
            "variables": _placeholder_page(
                "Variables", "the variable-scan view (follow-up migration ticket 06)"
            ),
            "movers": _placeholder_page(
                "Movers", "the moving-objects overlay (follow-up migration ticket 08)"
            ),
        }
        self._tab_ids: list[str] = []
        for tab_id, title in PHOTOMETRY_TABS:
            self._tabs.addTab(pages[tab_id], title)
            self._tab_ids.append(tab_id)
        layout.addWidget(self._tabs)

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
    def tab_widget(self) -> QTabWidget:
        """The workflow tab widget."""
        return self._tabs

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


def _placeholder_page(title: str, note: str) -> QWidget:
    """A placeholder tab page for a workflow still on GTK."""
    page = QWidget()
    layout = QVBoxLayout(page)
    label = QLabel(f"{title}\n\nThis view is still on GTK — ported by a follow-up "
                   f"pyside6-migration ticket ({note}).")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setStyleSheet("color: #9a9996;")
    layout.addWidget(label)
    return page
