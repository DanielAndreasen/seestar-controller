"""The cross-match overlay panel — the PySide6 port of
:mod:`seestar_controller.gaia.overlay_view` (pyside6-migration ticket 08).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.gaia.overlay`) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- :class:`CrossmatchOverlayView` — the port of
  :class:`~seestar_controller.gaia.overlay_view.CrossmatchOverlayView`: a
  **header row** (heading, the open stack's label, a **match-radius**
  :class:`QDoubleSpinBox` (arcsec) and a **G-limit** :class:`QDoubleSpinBox`,
  plus a **Cross-match** :class:`QPushButton` — changing either spin re-runs
  the cross-match on a worker thread, the Gaia query is cache-first so a
  radius-only change does no HTTP at all), the **annotated stack** on a
  :class:`~seestar_controller.qt.viewer.ImageCanvas` (zoom/pan; PIL ->
  :func:`~seestar_controller.qt.viewer.qpixmap_from_pil` — the Qt counterpart
  of the GTK ``texture_from_pil`` PNG-bytes pattern) over a placeholder page
  of a :class:`QStackedWidget`, and a **status label** (``"4/5 matched ·
  r=1.5″ · G<20"``, or a clean error message).

The view is a thin observer over the UNCHANGED pure
:class:`~seestar_controller.gaia.overlay.CrossmatchController` (the app owns
one shared instance, following the shared viewer controller; the window
passes it down via :func:`seestar_controller.qt.views.build_view` to the
Image ▸ "Solve & cross-match" page, which embeds this panel next to the
annotated WCS canvas — the cross-match panel of the image viewer, deferred
from ticket 03, ported in ticket 08, re-homed here from the Enhance page by
ui-layout ticket 05). It re-renders on every frozen
:class:`~seestar_controller.gaia.overlay.CrossmatchSnapshot`; listener
notifications that arrive from a worker thread are marshalled onto the Qt
main thread through the injected ``invoke_on_main`` — a zero-timer WITH the
``QApplication`` as context object
(:func:`seestar_controller.qt.viewer.invoke_on_main`) — and every marshalled
callback is wrapped in a ``try/except RuntimeError`` guard inside
:meth:`CrossmatchOverlayView._marshal`, so a queued callback that outlives
the widget (destroyed meanwhile) cannot crash the main loop (the
ticket-05/06/07 review lesson).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.gaia.overlay import (
    MAX_G_LIMIT,
    MAX_MATCH_RADIUS_ARCSEC,
    MIN_G_LIMIT,
    MIN_MATCH_RADIUS_ARCSEC,
    CrossmatchController,
    CrossmatchSnapshot,
)

from .viewer import ImageCanvas, invoke_on_main, qpixmap_from_pil

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


class CrossmatchOverlayView(QWidget):
    """The cross-match overlay panel of the image viewer: stack label +
    radius/G-limit controls + Cross-match button on top, the annotated stack
    on an :class:`~seestar_controller.qt.viewer.ImageCanvas` (over a
    placeholder page) below, and a status label — observing a
    :class:`~seestar_controller.gaia.overlay.CrossmatchController`.

    - ``crossmatch_controller`` — the pure-layer cross-match controller (the
      app's shared one, following the shared viewer controller); a fresh one
      is created when omitted, so the widget also works standalone;
    - ``invoke_on_main`` — marshals worker-thread completions onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        crossmatch_controller: CrossmatchController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = (
            crossmatch_controller
            if crossmatch_controller is not None
            else CrossmatchController(invoke_on_main=invoke_on_main)
        )
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._busy = False
        self._updating = False  # guard against programmatic signal loops

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(6)

        # header row: heading + stack label + radius + G limit + Cross-match
        header = QHBoxLayout()
        heading = QLabel("Cross-match")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        self._stack_label = QLabel("no stack open")
        self._stack_label.setStyleSheet("color: #9a9996;")
        self._stack_label.setToolTip(
            "The stack open in the image viewer (the cross-match target)"
        )
        header.addWidget(self._stack_label, stretch=1)
        header.addWidget(QLabel("r (\u2033)"))
        self._radius_spin = QDoubleSpinBox()
        self._radius_spin.setToolTip(
            "Match radius in arcseconds — changing it re-runs the cross-match "
            "(the Gaia query is cache-first)"
        )
        self._radius_spin.setRange(MIN_MATCH_RADIUS_ARCSEC, MAX_MATCH_RADIUS_ARCSEC)
        self._radius_spin.setSingleStep(0.1)
        self._radius_spin.setDecimals(1)
        self._radius_spin.setValue(self._controller.radius_arcsec)
        self._radius_spin.valueChanged.connect(self._on_radius_changed)
        header.addWidget(self._radius_spin)
        header.addWidget(QLabel("G <"))
        self._g_limit_spin = QDoubleSpinBox()
        self._g_limit_spin.setToolTip(
            "Gaia G magnitude limit — changing it re-queries Gaia DR3 "
            "(served from the disk cache when possible) and re-matches"
        )
        self._g_limit_spin.setRange(MIN_G_LIMIT, MAX_G_LIMIT)
        self._g_limit_spin.setSingleStep(0.5)
        self._g_limit_spin.setDecimals(1)
        self._g_limit_spin.setValue(self._controller.g_limit)
        self._g_limit_spin.valueChanged.connect(self._on_g_limit_changed)
        header.addWidget(self._g_limit_spin)
        self._run_button = QPushButton("Cross-match")
        self._run_button.setToolTip(
            "Detect the sources on the open stack, query Gaia DR3 around the "
            "field (cache-first), cross-match, and save the table"
        )
        self._run_button.clicked.connect(self._on_run_clicked)
        header.addWidget(self._run_button)
        layout.addLayout(header)

        # the annotated stack (or a placeholder)
        self._canvas = ImageCanvas()
        self._placeholder = QLabel(
            "No stack open — open a stack in the image viewer"
        )
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("color: #9a9996; font-size: 16px;")
        self._stack = QStackedWidget()
        self._stack.addWidget(self._placeholder)  # index 0
        self._stack.addWidget(self._canvas)  # index 1
        self._stack.setCurrentIndex(0)
        self._stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        layout.addWidget(self._stack, stretch=1)

        # status label (counts / clean error)
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        self._controller.add_listener(self._on_snapshot)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._render(self._controller.snapshot)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> CrossmatchController:
        """The pure-layer cross-match controller backing this view."""
        return self._controller

    @property
    def crossmatch_controller(self) -> CrossmatchController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def stack_label(self) -> QLabel:
        """The open-stack label."""
        return self._stack_label

    @property
    def radius_spin(self) -> QDoubleSpinBox:
        """The match-radius spin box (arcsec)."""
        return self._radius_spin

    @property
    def g_limit_spin(self) -> QDoubleSpinBox:
        """The G-limit spin box."""
        return self._g_limit_spin

    @property
    def run_button(self) -> QPushButton:
        """The Cross-match button."""
        return self._run_button

    @property
    def canvas(self) -> ImageCanvas:
        """The annotated-stack canvas."""
        return self._canvas

    @property
    def overlay_stack(self) -> QStackedWidget:
        """The canvas/placeholder stack."""
        return self._stack

    @property
    def placeholder(self) -> QLabel:
        """The placeholder page label."""
        return self._placeholder

    @property
    def status_label(self) -> QLabel:
        """The status label (counts / clean error)."""
        return self._status_label

    @property
    def busy(self) -> bool:
        """True while a worker-thread operation is running."""
        return self._busy

    # -- handlers -------------------------------------------------------------------------

    def _on_run_clicked(self) -> None:
        """Cross-match button: run the full pipeline on a worker thread."""
        self._run_async(lambda: self._controller.run_crossmatch())

    def _on_radius_changed(self, value: float) -> None:
        """Match-radius spin changed -> re-run the cross-match with the new
        radius (worker thread; cache-first, so no HTTP on a radius-only
        change)."""
        if self._updating:
            return
        self._run_async(lambda: self._controller.set_radius_arcsec(float(value)))

    def _on_g_limit_changed(self, value: float) -> None:
        """G-limit spin changed -> re-query Gaia + re-match (worker thread)."""
        if self._updating:
            return
        self._run_async(lambda: self._controller.set_g_limit(float(value)))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy)."""
        self._controller.remove_listener(self._on_snapshot)

    def _run_async(self, fn: Any) -> None:
        """Run ``fn`` on a daemon worker thread; the busy state is cleared on
        the main thread when it finishes (marshalled through the injected
        ``invoke_on_main`` — a zero-timer WITH the ``QApplication`` as
        context object — wrapped in the destroyed-widget guard of
        :meth:`_marshal`). The busy flag is committed here, when the work
        actually starts."""
        if self._busy:
            return
        self._busy = True
        self._run_button.setEnabled(False)

        def work() -> None:
            try:
                fn()
            except Exception:  # never propagate to the thread
                logger.exception("crossmatch overlay worker failed")
            finally:
                self._marshal(self._on_work_done)

        threading.Thread(target=work, name="seestar-qt-crossmatch", daemon=True).start()

    def _on_work_done(self) -> None:
        self._busy = False
        self._run_button.setEnabled(True)

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, render: Callable[[], None]) -> None:
        """Run ``render`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when the listener was
        called from a worker thread. The callback is wrapped in a
        ``try/except RuntimeError`` guard at EVERY call site, so a queued
        callback that outlives the widget (destroyed meanwhile) cannot crash
        the main loop (the ticket-05/06/07 review lesson)."""
        def run() -> None:
            try:
                render()
            except RuntimeError:
                logger.debug("crossmatch overlay callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: CrossmatchSnapshot) -> None:
        """Controller listener: render on the Qt main thread (notifications
        may come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _render(self, snapshot: CrossmatchSnapshot) -> None:
        """Render a frozen snapshot: the controls (without re-triggering
        them), the stack label, the annotated stack, and the status."""
        self._updating = True
        try:
            self._radius_spin.blockSignals(True)
            self._g_limit_spin.blockSignals(True)
            try:
                if abs(self._radius_spin.value() - snapshot.radius_arcsec) > 1e-9:
                    self._radius_spin.setValue(snapshot.radius_arcsec)
                if abs(self._g_limit_spin.value() - snapshot.g_limit) > 1e-9:
                    self._g_limit_spin.setValue(snapshot.g_limit)
            finally:
                self._radius_spin.blockSignals(False)
                self._g_limit_spin.blockSignals(False)
        finally:
            self._updating = False
        self._stack_label.setText(snapshot.stack_label or "no stack open")
        if snapshot.image is not None:
            try:
                self._canvas.set_pixmap(qpixmap_from_pil(snapshot.image))
                self._stack.setCurrentWidget(self._canvas)
            except Exception:  # noqa: BLE001 - a bad image must never break the view
                self._canvas.clear()
                self._stack.setCurrentWidget(self._placeholder)
        else:
            self._canvas.clear()
            self._stack.setCurrentWidget(self._placeholder)
        if snapshot.error is not None:
            self._set_status(snapshot.error, error=True)
        else:
            self._set_status(snapshot.status or "", error=False)

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "CrossmatchOverlayView",
]
