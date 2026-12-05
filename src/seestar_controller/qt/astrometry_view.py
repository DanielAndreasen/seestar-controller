"""The standalone Astrometry page — the PySide6 port of the astrometry
widgets of :mod:`seestar_controller.astrometry.view` (pyside6-migration
ticket 05).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.astrometry.controller` / `.annotate` / `.export`)
or eagerly by the package ``__init__`` — the pure layer stays toolkit-free
and headless-testable (see ``tests/test_pyside6_boundary.py``).

Qt counterparts of the astrometry widgets:

- :class:`AnnotatedImageView` — the annotated-image canvas with the WCS
  overlay: the open stack rendered by the UNCHANGED pure
  :mod:`seestar_controller.astrometry` export/annotate layer (star labels +
  Gaia G mags from the persisted cross-match, the FOV rectangle with corner
  sky coordinates, the scale bar — drawn by
  :func:`~seestar_controller.astrometry.annotate.render_annotated_stack`)
  shown on a :class:`~seestar_controller.qt.viewer.ImageCanvas` (zoom/pan)
  over a placeholder page. The render goes through the pure
  :class:`~seestar_controller.astrometry.controller.SolveController`'s
  public :meth:`~...SolveController.export_annotated_png` (to a temp file,
  read back as PNG bytes) on a daemon worker thread — the controller
  marshals the store calls onto the db-owning thread itself — and the
  pixmap update lands on the Qt main thread through the injected
  ``invoke_on_main`` (a zero-timer WITH the ``QApplication`` as context
  object, :func:`seestar_controller.qt.viewer.invoke_on_main`). The view
  re-renders when the open stack changes and after a solve (a new WCS +
  cross-match rows change the annotated overlay), keyed on the snapshot's
  stack/solve identity so the export's own status update never re-triggers
  a render. An info line under the canvas carries the WCS readout (solved
  center RA/Dec, pixel scale, solver, star count, RMS — from the persisted
  ``frame_wcs`` record).
- :class:`AstrometryPage` — the standalone astrometry page: the solve
  controls (the ticket-03 :class:`~seestar_controller.qt.enhance_view.SolvePanel`
  — Solve + Export annotated PNG of the open stack — reused, not
  re-ported) on top and the :class:`AnnotatedImageView` below, driven by the
  app's shared pure
  :class:`~seestar_controller.astrometry.controller.SolveController`
  (which follows the shared viewer controller's open stack; the app window
  passes both via :func:`seestar_controller.qt.views.build_view`; fresh
  ones are created when omitted, so the page also constructs standalone).

The page is wired as ``build_view("astrometry")`` — a Qt-shell navigation
entry (:data:`seestar_controller.qt.views.QT_VIEWS`) beyond the pure-layer
view list, which is unchanged.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.astrometry.controller import SolveController, SolveSnapshot
from seestar_controller.astrometry.wcs import header_pixel_scale_arcsec
from seestar_controller.enhance.viewer_controller import ViewerController

from .enhance_view import ShowToast, SolvePanel
from .viewer import ImageCanvas, invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructors take an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main


class AnnotatedImageView(QWidget):
    """The annotated-image canvas of the astrometry page: the open stack
    with the WCS overlay (FOV rectangle + corner sky coordinates + scale
    bar + star labels/G mags, rendered by the pure astrometry annotate
    layer) on an :class:`~seestar_controller.qt.viewer.ImageCanvas`, over a
    placeholder page, with an info line (the WCS readout) and a status
    label — observing a
    :class:`~seestar_controller.astrometry.controller.SolveController`.

    - ``solve_controller`` — the pure-layer solve controller (the app's
      shared one, following the shared viewer controller); a fresh one is
      created when omitted, so the widget also works standalone;
    - ``invoke_on_main`` — marshals worker-thread completions onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        solve_controller: SolveController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = (
            solve_controller if solve_controller is not None else SolveController()
        )
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._busy = False
        self._png_bytes = b""
        self._render_key: tuple[Any, ...] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # header row: heading + Refresh
        header = QHBoxLayout()
        heading = QLabel("Annotated image (WCS overlay)")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        header.addStretch(1)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-render the annotated image (star labels + G mags, FOV "
            "rectangle + corner sky coordinates, scale bar) of the open stack"
        )
        self._refresh_button.clicked.connect(lambda _c=False: self.refresh_annotated())
        header.addWidget(self._refresh_button)
        layout.addLayout(header)

        # canvas | placeholder
        self._canvas = ImageCanvas()
        self._placeholder = QLabel("no stack open")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("color: #9a9996; font-size: 16px;")
        self._stack = QStackedWidget()
        self._stack.addWidget(self._placeholder)  # index 0
        self._stack.addWidget(self._canvas)  # index 1
        self._stack.setCurrentIndex(0)
        self._stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        layout.addWidget(self._stack, stretch=1)

        # info line (the WCS readout) + status label (render errors)
        self._info_label = QLabel("")
        self._info_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._info_label.setStyleSheet("color: #9a9996;")
        layout.addWidget(self._info_label)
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
    def controller(self) -> SolveController:
        """The pure-layer solve controller backing this view."""
        return self._controller

    @property
    def solve_controller(self) -> SolveController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def canvas(self) -> ImageCanvas:
        """The annotated-image canvas."""
        return self._canvas

    @property
    def preview_stack(self) -> QStackedWidget:
        """The canvas/placeholder stack."""
        return self._stack

    @property
    def placeholder(self) -> QLabel:
        """The placeholder page label."""
        return self._placeholder

    @property
    def info_label(self) -> QLabel:
        """The WCS-readout info line."""
        return self._info_label

    @property
    def status_label(self) -> QLabel:
        """The status label (render errors)."""
        return self._status_label

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button (re-renders the annotated image)."""
        return self._refresh_button

    @property
    def busy(self) -> bool:
        """True while an annotated render runs on the worker thread."""
        return self._busy

    @property
    def png_bytes(self) -> bytes:
        """The current annotated PNG bytes (empty before the first render)."""
        return self._png_bytes

    def refresh_annotated(self) -> None:
        """(Re-)render the annotated image of the open stack: the pure
        :meth:`~seestar_controller.astrometry.controller.SolveController.export_annotated_png`
        (to a temp file, read back as PNG bytes) runs on a daemon worker
        thread — the controller marshals its store calls onto the
        db-owning thread itself — and the pixmap update lands on the main
        thread through ``invoke_on_main``."""
        if self._busy:
            return  # a render is in flight; _on_render_done re-checks the key
        controller = self._controller
        snapshot = controller.snapshot
        # commit the render key only now that the render actually starts — a
        # snapshot change arriving mid-render leaves the key stale, so the
        # completion re-renders instead of showing a stale overlay (see
        # _on_render_done)
        self._render_key = self._key_of(snapshot)
        project = getattr(controller, "project", None)
        frame_id = snapshot.stack_frame_id
        if project is None or frame_id is None:
            self._png_bytes = b""
            self._canvas.clear()
            if project is None:
                self._show_placeholder("no project — open one in the Projects view")
            else:
                self._show_placeholder(
                    "no stack open — open a stack in the Enhance viewer"
                )
            self._set_status("", error=False)
            return
        self._busy = True
        self._refresh_button.setEnabled(False)
        # a private temp file (mkstemp), never a predictable shared path
        fd, tmp_name = tempfile.mkstemp(
            prefix="seestar-qt-annotated-", suffix=".png"
        )
        os.close(fd)
        tmp = Path(tmp_name)

        def work() -> None:
            png = b""
            error: str | None = None
            try:
                snap = controller.export_annotated_png(tmp)
                if snap.error is not None:
                    error = snap.error
                else:
                    png = tmp.read_bytes()
            except Exception as exc:  # shown inline, never crash the view
                logger.exception("annotated render failed")
                error = f"{type(exc).__name__}: {exc}"
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            self._marshal(lambda: self._on_render_done(png, error))

        threading.Thread(target=work, name="seestar-qt-annotated", daemon=True).start()

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, fn: Callable[[], None]) -> None:
        """Queue ``fn`` on the main thread through the injected
        ``invoke_on_main`` — skipping it when the widget was destroyed
        meanwhile (a queued zero-timer callback can outlive the widget)."""
        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("astrometry view callback on a destroyed widget")

        self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: SolveSnapshot) -> None:
        """Controller listener: render on the main thread (notifications may
        come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        if threading.get_ident() == self._main_thread_id:
            self._render(snapshot)
        else:
            self._marshal(lambda: self._render(snapshot))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy)."""
        self._controller.remove_listener(self._on_snapshot)

    def _key_of(self, snapshot: SolveSnapshot) -> tuple[Any, ...]:
        """The render key of a snapshot: the open stack plus the solve
        identity — a new solve (new persisted WCS / outcome) re-renders the
        annotated overlay, while the export's own status update does not."""
        solved = snapshot.solved
        return (
            snapshot.stack_frame_id,
            solved.solved_at if solved is not None else None,
            snapshot.last_solver,
            snapshot.last_n_stars,
            snapshot.last_rms_arcsec,
        )

    def _render(self, snapshot: SolveSnapshot) -> None:
        """Render a frozen snapshot: the WCS-readout info line, and the
        annotated image when the render key changed (a new stack or a new
        solve). The key itself is committed by :meth:`refresh_annotated`
        only when the render actually starts — a snapshot change arriving
        while a render is in flight leaves the key stale, so the completion
        re-renders instead of leaving a stale overlay."""
        self._update_info(snapshot)
        if self._key_of(snapshot) != self._render_key:
            self.refresh_annotated()

    def _update_info(self, snapshot: SolveSnapshot) -> None:
        """The WCS-readout info line: the persisted solve's center, pixel
        scale, solver, star count and RMS, else the last solve's outcome,
        else the open stack's label."""
        solved = snapshot.solved
        if solved is not None:
            parts = [
                (
                    f"RA {solved.center_ra_deg:.4f}\u00b0 "
                    f"Dec {solved.center_dec_deg:+.4f}\u00b0"
                )
            ]
            scale = header_pixel_scale_arcsec(solved.cards)
            if scale is not None:
                parts.append(f"{scale:.3f}\u2033/px")
            parts.append(f"{solved.solver} \u00b7 {solved.n_stars} stars")
            if solved.rms_arcsec is not None:
                parts.append(f"RMS {solved.rms_arcsec:.2f}\u2033")
            self._info_label.setText("WCS \u00b7 " + " \u00b7 ".join(parts))
        elif snapshot.last_center is not None:
            self._info_label.setText(
                f"last solve: RA {snapshot.last_center[0]:.4f}\u00b0 "
                f"Dec {snapshot.last_center[1]:+.4f}\u00b0 "
                f"({snapshot.last_solver}, {snapshot.last_n_stars} stars)"
            )
        else:
            self._info_label.setText(snapshot.stack_label or "")

    def _on_render_done(self, png: bytes, error: str | None) -> None:
        """Worker completion (on the main thread via ``invoke_on_main``):
        show the annotated PNG on the canvas, or the placeholder/error."""
        self._busy = False
        self._refresh_button.setEnabled(True)
        if error is not None:
            self._set_status(error, error=True)
            if not self._canvas.has_image():
                self._show_placeholder("annotated image unavailable")
        elif not png:
            self._set_status("annotated render produced no image", error=True)
        else:
            pixmap = QPixmap()
            if not pixmap.loadFromData(png):
                self._set_status("annotated PNG could not be decoded", error=True)
                if not self._canvas.has_image():
                    self._show_placeholder("annotated image unavailable")
            else:
                self._png_bytes = png
                self._canvas.set_pixmap(pixmap)
                self._stack.setCurrentWidget(self._canvas)
                self._set_status("", error=False)
        # the snapshot may have changed while the render ran — render again
        snapshot = self._controller.snapshot
        if self._key_of(snapshot) != self._render_key:
            self._render(snapshot)

    def _show_placeholder(self, text: str) -> None:
        """Clear the canvas and show the placeholder page."""
        self._png_bytes = b""
        self._canvas.clear()
        self._placeholder.setText(text)
        self._stack.setCurrentWidget(self._placeholder)

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(
            "color: #c01c28;" if error else "color: #9a9996;"
        )
        self._status_label.setProperty("error", error)


class AstrometryPage(QWidget):
    """The standalone astrometry page: the solve controls (the ticket-03
    :class:`~seestar_controller.qt.enhance_view.SolvePanel` — Solve + Export
    annotated PNG of the open stack, reporting outcomes through
    ``show_toast``) on top, and the :class:`AnnotatedImageView` (the
    annotated image with the WCS overlay) below.

    ``solve_controller`` is the app's shared
    :class:`~seestar_controller.astrometry.controller.SolveController`
    (following the shared viewer controller's open stack) and
    ``viewer_controller`` the shared
    :class:`~seestar_controller.enhance.viewer_controller.ViewerController`
    — the app window passes both via
    :func:`seestar_controller.qt.views.build_view`; when omitted, the page
    creates its own solve controller following its own viewer controller,
    so it also constructs standalone. ``invoke_on_main`` marshals
    worker-thread results onto the Qt main thread (default:
    :func:`seestar_controller.qt.viewer.invoke_on_main` — a zero-timer WITH
    the ``QApplication`` as context object).
    """

    #: The view id of this page (a Qt-shell navigation entry — see
    #: :data:`seestar_controller.qt.views.QT_VIEWS`).
    view_id = "astrometry"

    def __init__(
        self,
        solve_controller: SolveController | None = None,
        viewer_controller: ViewerController | None = None,
        *,
        show_toast: ShowToast | None = None,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if viewer_controller is None and solve_controller is not None:
            viewer_controller = getattr(solve_controller, "viewer_controller", None)
        self._viewer_controller = (
            viewer_controller if viewer_controller is not None else ViewerController()
        )
        self._solve_controller = (
            solve_controller
            if solve_controller is not None
            else SolveController(
                viewer_controller=self._viewer_controller,
                invoke_on_main=invoke_on_main,
            )
        )
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._solve_panel = SolvePanel(
            self._solve_controller,
            show_toast=show_toast,
            invoke_on_main=self._invoke_on_main,
        )
        layout.addWidget(self._solve_panel)
        self._annotated_view = AnnotatedImageView(
            self._solve_controller,
            invoke_on_main=self._invoke_on_main,
        )
        layout.addWidget(self._annotated_view, stretch=1)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def solve_controller(self) -> SolveController:
        """The shared pure-layer solve controller driving this page."""
        return self._solve_controller

    @property
    def viewer_controller(self) -> ViewerController:
        """The shared pure-layer viewer controller backing this page."""
        return self._viewer_controller

    @property
    def solve_panel(self) -> SolvePanel:
        """The solve controls (Solve + Export annotated PNG)."""
        return self._solve_panel

    @property
    def annotated_view(self) -> AnnotatedImageView:
        """The annotated-image canvas with the WCS overlay."""
        return self._annotated_view


__all__ = [
    "AnnotatedImageView",
    "AstrometryPage",
]
