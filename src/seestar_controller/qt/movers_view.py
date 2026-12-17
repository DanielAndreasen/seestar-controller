"""The Science ▸ Astrometry page — the PySide6 home of the moving-object
overlay (ui-layout ticket 07: the Movers tab moved out of the Photometry
page onto this page; the Variables tab stayed in Photometry).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer or eagerly by
the package ``__init__`` — the pure layer stays toolkit-free and
headless-testable (see ``tests/test_pyside6_boundary.py``).

:class:`MoversPage` is a full-page host for the
:class:`~seestar_controller.qt.mover_overlay_view.MoverOverlayView` (the
ported mover overlay/blink widget, pyside6-migration ticket 08) — the page
is just the overlay stretched over the whole page. It is driven by the
app's shared pure controllers, passed in via
:func:`seestar_controller.qt.views.build_view`: ``mover_controller`` (the
shared :class:`~seestar_controller.moving_objects.overlay.MoverController`
following the shared viewer controller's project) and
``viewer_controller`` (the shared
:class:`~seestar_controller.enhance.viewer_controller.ViewerController`).
When either is omitted the page creates its own — the mover controller
following the page's own viewer controller — so the page also constructs
standalone. ``show_view`` is the app window's view switch, forwarded like
the other pages receive it (page-level navigation actions, e.g. an
empty-state pointer, go through it). ``invoke_on_main`` marshals worker-thread
callbacks onto the Qt main thread (a zero-timer WITH the ``QApplication`` as
context object — :func:`seestar_controller.qt.viewer.invoke_on_main`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtWidgets import QVBoxLayout, QWidget

from seestar_controller.enhance.viewer_controller import ViewerController
from seestar_controller.moving_objects import MoverController

from .mover_overlay_view import MoverOverlayView
from .viewer import invoke_on_main

#: The module-level marshalling helper under a non-shadowed name (the page
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main


class MoversPage(QWidget):
    """The Science ▸ Astrometry page: the mover overlay/blink view
    (session selector + Detect movers + MPC lookup + movers list +
    annotated frame + blink controls) stretched over the whole page.

    - ``mover_controller`` — the app's shared pure-layer
      :class:`~seestar_controller.moving_objects.overlay.MoverController`
      (following the shared viewer controller's project); a fresh one
      following the page's own viewer controller is created when omitted, so
      the page also constructs standalone;
    - ``viewer_controller`` — the shared
      :class:`~seestar_controller.enhance.viewer_controller.ViewerController`
      (defaults to the mover controller's own viewer controller, else a fresh
      one);
    - ``show_view`` — the app window's view switch (forwarded for page-level
      navigation actions; may be None when standalone);
    - ``invoke_on_main`` — marshals worker-thread callbacks onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    #: The pure-layer view id of this page (Science ▸ Astrometry).
    view_id = "movers"

    def __init__(
        self,
        mover_controller: MoverController | None = None,
        viewer_controller: ViewerController | None = None,
        show_view: Callable[[str], Any] | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        if viewer_controller is None and mover_controller is not None:
            viewer_controller = mover_controller.viewer_controller  # type: ignore[union-attr]
        self._viewer_controller = (
            viewer_controller if viewer_controller is not None else ViewerController()
        )
        self._mover_controller = (
            mover_controller
            if mover_controller is not None
            else MoverController(
                viewer_controller=self._viewer_controller,
                invoke_on_main=self._invoke_on_main,
            )
        )
        if self._mover_controller.viewer_controller is None:
            self._mover_controller.attach_viewer(self._viewer_controller)
        self._show_view = show_view

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._mover_overlay = MoverOverlayView(
            self._mover_controller, invoke_on_main=self._invoke_on_main
        )
        layout.addWidget(self._mover_overlay, stretch=1)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def mover_controller(self) -> MoverController:
        """The shared pure-layer mover controller driving this page."""
        return self._mover_controller

    @property
    def viewer_controller(self) -> ViewerController:
        """The shared pure-layer viewer controller backing this page."""
        return self._viewer_controller

    @property
    def mover_overlay(self) -> MoverOverlayView:
        """The mover overlay/blink widget hosted by this page."""
        return self._mover_overlay

    @property
    def show_view(self) -> Callable[[str], Any] | None:
        """The window's view switch forwarded to this page (None standalone)."""
        return self._show_view


__all__ = [
    "MoversPage",
]
