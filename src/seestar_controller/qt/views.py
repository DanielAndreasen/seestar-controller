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
per-op sliders | before/after preview + persistence buttons, with the
astrometry solve panel below, driven by the shared pure viewer / editor /
cross-match / solve controllers passed in via :func:`build_view`). The
**Photometry** page is ported too (pyside6-migration ticket 04 —
:class:`~seestar_controller.qt.photometry_view.PhotometryPage`: the "Pick
stars" tab with the star picker + catalog-comps panel and the "Run
photometry" tab with the results panel, driven by the shared pure
viewer / pick / suggest / run controllers passed in via :func:`build_view`).
The other pages are placeholder pages until their follow-up migration
tickets port them (lightcurve, H-R diagram, projects).

:func:`build_view` is the factory the app window uses — the Qt counterpart
of ``seestar_controller.ui.views.build_view``.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from seestar_controller.astrometry.controller import SolveController
from seestar_controller.enhance.editor_controller import EditorController
from seestar_controller.enhance.viewer_controller import ViewerController
from seestar_controller.gaia.overlay import CrossmatchController
from seestar_controller.observing.observe_controller import ObserveController
from seestar_controller.observing.queue_controller import PlanQueueController
from seestar_controller.photometry.picking import PickController
from seestar_controller.photometry.run import RunController
from seestar_controller.photometry.suggest import SuggestionController
from seestar_controller.ui.state import AppState, UnknownViewError, view_by_id

from .enhance_view import EnhancePage
from .observe_view import ObserveView
from .photometry_view import PhotometryPage

#: Minimum content height of a page (pixels) — pages scroll instead of
#: demanding their full natural height.
PAGE_MIN_CONTENT_HEIGHT = 200


class PlaceholderView(QWidget):
    """A placeholder page for a view that is still on GTK (ported by a
    follow-up pyside6-migration ticket): a centered note naming the view."""

    def __init__(self, view_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._view_id = view_id
        try:
            title = view_by_id(view_id).title
        except UnknownViewError:
            title = view_id
        layout = QVBoxLayout(self)
        label = QLabel(
            f"{title}\n\nThis view is still on GTK — ported by a follow-up "
            "pyside6-migration ticket."
        )
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setStyleSheet("color: #9a9996;")
        layout.addWidget(label)

    @property
    def view_id(self) -> str:
        """The pure-layer view id of this page."""
        return self._view_id


class QtObservePage(ObserveView):
    """The Observe page: the ported Observe view plus its pure-layer view id,
    so the window can treat every page uniformly."""

    def __init__(self, observe_controller: ObserveController, **kwargs: Any) -> None:
        super().__init__(observe_controller, **kwargs)
        self._view_id = "observe"

    @property
    def view_id(self) -> str:
        return self._view_id


class QtEnhancePage(EnhancePage):
    """The Enhance page: the ported enhance editor + solve panel (the
    pure-layer view id ``"enhance"`` is :attr:`EnhancePage.view_id`), so the
    window can treat every page uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class QtPhotometryPage(PhotometryPage):
    """The Photometry page: the ported star picker + results panel (the
    pure-layer view id ``"photometry"`` is :attr:`PhotometryPage.view_id`),
    so the window can treat every page uniformly."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


def build_view(
    view_id: str,
    *,
    queue_controller: PlanQueueController | None = None,
    observe_controller: ObserveController | None = None,
    viewer_controller: ViewerController | None = None,
    editor_controller: EditorController | None = None,
    crossmatch_controller: CrossmatchController | None = None,
    solve_controller: SolveController | None = None,
    picker_controller: PickController | None = None,
    suggest_controller: SuggestionController | None = None,
    run_controller: RunController | None = None,
    show_toast: Any = None,
    project: Any = None,
    app_state: AppState | None = None,
    invoke_on_main: Any = None,
) -> QWidget:
    """Construct the widget for ``view_id``.

    Raises :class:`~seestar_controller.ui.state.UnknownViewError` for an id
    not in the pure-layer view list. ``queue_controller`` /
    ``observe_controller`` / ``project`` are forwarded to the Observe page
    (fresh controllers are created when omitted, so the page also constructs
    standalone — see the standalone fallback below for what ``app_state``
    defaults to). ``viewer_controller`` / ``editor_controller`` /
    ``crossmatch_controller`` / ``solve_controller`` / ``show_toast`` are
    forwarded to the Enhance page (pyside6-migration ticket 03 — fresh
    controllers are created when omitted, so the page also constructs
    standalone); ``picker_controller`` / ``viewer_controller`` /
    ``suggest_controller`` / ``run_controller`` are forwarded to the
    Photometry page (pyside6-migration ticket 04 — fresh controllers are
    created when omitted, following the page's own viewer controller, so the
    page also constructs standalone); ``invoke_on_main`` is bound to the
    controllers and widgets that marshal worker-thread results onto the main
    thread (the app passes its zero-timer
    :func:`seestar_controller.qt.app.invoke_on_main`).

    Standalone fallback: when ``observe_controller`` is omitted, one is
    built over ``app_state`` — or, when that is omitted too, a default
    ``AppState()``. Note the default constructor only *resolves* the
    standard settings path (``SEESTAR_SETTINGS_PATH`` >
    ``~/.config/seestar-controller/settings.json``); the page itself never
    reads or writes that file. Pass an explicit ``app_state`` (e.g. one
    rooted in a tmp dir) to keep even the path resolution out of the real
    config dir.
    """
    view_by_id(view_id)  # raises UnknownViewError for an unknown id
    if view_id == "observe":
        kwargs: dict[str, Any] = {}
        if queue_controller is not None:
            kwargs["queue_controller"] = queue_controller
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
            observe_controller, project=project, **kwargs
        )
    if view_id == "enhance":
        kwargs = {}
        if viewer_controller is not None:
            kwargs["viewer_controller"] = viewer_controller
        if editor_controller is not None:
            kwargs["editor_controller"] = editor_controller
        if crossmatch_controller is not None:
            kwargs["crossmatch_controller"] = crossmatch_controller
        if solve_controller is not None:
            kwargs["solve_controller"] = solve_controller
        if show_toast is not None:
            kwargs["show_toast"] = show_toast
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtEnhancePage(**kwargs)
    if view_id == "photometry":
        kwargs = {}
        if viewer_controller is not None:
            kwargs["viewer_controller"] = viewer_controller
        if picker_controller is not None:
            kwargs["picker_controller"] = picker_controller
        if suggest_controller is not None:
            kwargs["suggest_controller"] = suggest_controller
        if run_controller is not None:
            kwargs["run_controller"] = run_controller
        if invoke_on_main is not None:
            kwargs["invoke_on_main"] = invoke_on_main
        return QtPhotometryPage(**kwargs)
    return PlaceholderView(view_id)
