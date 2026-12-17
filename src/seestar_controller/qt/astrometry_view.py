"""The Image ▸ "Solve & cross-match" page — the PySide6 port of the
astrometry widgets of :mod:`seestar_controller.astrometry.view`
(pyside6-migration ticket 05), combined with the Gaia cross-match overlay by
ui-layout ticket 05 so stacks AND individual sub-frames can be solved and
cross-matched from this one page.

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
- :class:`AstrometryPage` — the Image ▸ "Solve & cross-match" page
  (ui-layout ticket 05): the **frame list**
  (:class:`~seestar_controller.qt.viewer.EntryListWidget` over the shared
  viewer controller — "Show all frames" lists the subs too, and opening any
  entry — a stack OR a sub-frame — makes it the solve + cross-match target,
  since both controllers follow the viewer's open frame) on the left; on the
  right the solve controls (the ticket-03
  :class:`~seestar_controller.qt.enhance_view.SolvePanel` — Solve + Export
  annotated PNG of the open frame — reused, not re-ported) on top, and the
  :class:`AnnotatedImageView` next to the
  :class:`~seestar_controller.qt.gaia_overlay_view.CrossmatchOverlayView`
  (moved here from the Enhance page by ui-layout ticket 05 — reused, not
  duplicated) below it. The page is driven by the app's shared pure
  :class:`~seestar_controller.astrometry.controller.SolveController` and
  :class:`~seestar_controller.gaia.overlay.CrossmatchController` (both
  following the shared viewer controller; the app window passes them via
  :func:`seestar_controller.qt.views.build_view`; fresh ones are created when
  omitted, so the page also constructs standalone).

The page is wired as ``build_view("astrometry")`` — a Qt-shell navigation
entry (:data:`seestar_controller.qt.views.QT_VIEWS`, re-homed under the Image
group as "Solve & cross-match" by ui-layout ticket 01) beyond the
pure-layer view list, which is unchanged.

Also in this module (pyside6-migration ticket 10 — the drift plot deferred
from ticket 05):

- :class:`DriftCanvas` — the drift plot canvas: the pure-rendered PNG
  (:func:`~seestar_controller.astrometry.plot.render_drift_png`, matplotlib
  Agg -> PNG bytes) blitted CONTAIN-fitted and centered on a
  :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` (the same
  pattern as the ticket-10 :class:`~seestar_controller.qt.visibility_view.TimelineCanvas`;
  no mouse events — the GTK original's plot has none);
- :class:`DriftPlotView` — the drift plot of the Observe page: a session
  :class:`QComboBox`, **Refresh** and **Export PNG** buttons (a
  :class:`QFileDialog` save dialog; the programmatic :meth:`DriftPlotView.export_png`
  drives the same write), the RA/Dec-offset-vs-time plot over a placeholder
  page (:class:`QStackedWidget`), and a status label — observing a
  :class:`~seestar_controller.astrometry.controller.DriftController` (the
  app's shared one, following the shared viewer controller). Refresh /
  session selection run on a daemon worker thread with the busy flag
  committed when the work starts; listener notifications from a worker
  thread are marshalled onto the Qt main thread through the injected
  ``invoke_on_main`` with the ``try/except RuntimeError`` destroyed-widget
  guard in :meth:`DriftPlotView._marshal`.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.astrometry.controller import (
    DriftController,
    DriftSnapshot,
    SolveController,
    SolveSnapshot,
)
from seestar_controller.astrometry.drift import DriftError
from seestar_controller.astrometry.plot import (
    DEFAULT_HEIGHT_PX as DRIFT_HEIGHT_PX,
)
from seestar_controller.astrometry.plot import (
    DEFAULT_WIDTH_PX as DRIFT_WIDTH_PX,
)
from seestar_controller.astrometry.wcs import header_pixel_scale_arcsec
from seestar_controller.enhance.viewer_controller import (
    ViewerController,
    ViewerSnapshot,
)
from seestar_controller.gaia.overlay import CrossmatchController

from .enhance_view import ShowToast, SolvePanel
from .gaia_overlay_view import CrossmatchOverlayView
from .viewer import EntryListWidget, ImageCanvas, invoke_on_main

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
                    "no frame open — select a frame in the list"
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
    """The Image ▸ "Solve & cross-match" page (ui-layout ticket 05): the
    **frame list** on the left (the
    :class:`~seestar_controller.qt.viewer.EntryListWidget` over the shared
    viewer controller — "Show all frames" also lists the sub-frames, and
    opening any entry, a stack OR a sub, makes it the solve + cross-match
    target, since both controllers follow the viewer's open frame), and on the
    right the solve controls (the ticket-03
    :class:`~seestar_controller.qt.enhance_view.SolvePanel` — Solve + Export
    annotated PNG of the open frame, reporting outcomes through
    ``show_toast``) on top, with the :class:`AnnotatedImageView` (the
    annotated image with the WCS overlay) and the
    :class:`~seestar_controller.qt.gaia_overlay_view.CrossmatchOverlayView`
    (the Gaia cross-match overlay, moved here from the Enhance page) side by
    side below.

    ``solve_controller`` is the app's shared
    :class:`~seestar_controller.astrometry.controller.SolveController` and
    ``crossmatch_controller`` the shared
    :class:`~seestar_controller.gaia.overlay.CrossmatchController` (both
    following the shared viewer controller's open frame) and
    ``viewer_controller`` the shared
    :class:`~seestar_controller.enhance.viewer_controller.ViewerController`
    — the app window passes all three via
    :func:`seestar_controller.qt.views.build_view`; when omitted, the page
    creates its own controllers following its own viewer controller,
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
        crossmatch_controller: CrossmatchController | None = None,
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
        self._crossmatch_controller = (
            crossmatch_controller
            if crossmatch_controller is not None
            else CrossmatchController(
                viewer_controller=self._viewer_controller,
                invoke_on_main=invoke_on_main,
            )
        )
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()

        # left: the frame list (stacks + mosaics; subs/enhanced behind the
        # "Show all frames" toggle) — selecting a row opens the frame in the
        # shared viewer controller, which drives BOTH the solve and the
        # cross-match controllers below
        self._entries = EntryListWidget(self._viewer_controller)

        # right: solve panel on top, the WCS-annotated canvas next to the
        # Gaia cross-match overlay below
        self._solve_panel = SolvePanel(
            self._solve_controller,
            show_toast=show_toast,
            invoke_on_main=self._invoke_on_main,
        )
        self._annotated_view = AnnotatedImageView(
            self._solve_controller,
            invoke_on_main=self._invoke_on_main,
        )
        self._crossmatch_overlay = CrossmatchOverlayView(
            self._crossmatch_controller,
            invoke_on_main=self._invoke_on_main,
        )
        canvases = QSplitter(Qt.Orientation.Horizontal)
        canvases.addWidget(self._annotated_view)
        canvases.addWidget(self._crossmatch_overlay)
        canvases.setStretchFactor(0, 1)
        canvases.setStretchFactor(1, 1)
        canvases.setSizes([520, 520])
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(self._solve_panel)
        right_layout.addWidget(canvases, stretch=1)
        self._canvas_splitter = canvases

        layout = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(self._entries)
        layout.addWidget(right)
        layout.setStretchFactor(0, 0)
        layout.setStretchFactor(1, 1)
        layout.setSizes([300, 1000])
        self._splitter = layout
        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(layout)

        # the frame list is driven by the viewer controller's snapshots (the
        # same pattern as the Enhance editor's entry list)
        self._viewer_controller.add_listener(self._on_viewer_snapshot)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._render_entries(self._viewer_controller.snapshot)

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
    def crossmatch_controller(self) -> CrossmatchController:
        """The shared pure-layer cross-match controller driving the overlay."""
        return self._crossmatch_controller

    @property
    def entries(self) -> EntryListWidget:
        """The frame list (stacks + mosaics; subs behind "Show all frames")."""
        return self._entries

    @property
    def frame_list(self) -> EntryListWidget:
        """Alias of :attr:`entries`."""
        return self._entries

    @property
    def solve_panel(self) -> SolvePanel:
        """The solve controls (Solve + Export annotated PNG)."""
        return self._solve_panel

    @property
    def annotated_view(self) -> AnnotatedImageView:
        """The annotated-image canvas with the WCS overlay."""
        return self._annotated_view

    @property
    def crossmatch_overlay(self) -> CrossmatchOverlayView:
        """The Gaia cross-match overlay panel (moved here from the Enhance
        page by ui-layout ticket 05)."""
        return self._crossmatch_overlay

    # -- viewer listener (drives the frame list) --------------------------------------

    def _marshal(self, fn: Callable[[], None]) -> None:
        """Queue ``fn`` on the main thread through the injected
        ``invoke_on_main`` — skipped when the widget was destroyed meanwhile
        (a queued zero-timer callback can outlive the widget)."""
        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("astrometry page callback on a destroyed widget")

        self._invoke_on_main(run)

    def _on_viewer_snapshot(self, snapshot: ViewerSnapshot) -> None:
        """Viewer listener: re-render the frame list on the main thread
        (notifications may come from a worker thread, so marshal through the
        injected ``invoke_on_main``; on the main thread render directly)."""
        if threading.get_ident() == self._main_thread_id:
            self._render_entries(snapshot)
        else:
            self._marshal(lambda: self._render_entries(snapshot))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the viewer controller."""
        self._viewer_controller.remove_listener(self._on_viewer_snapshot)

    def _render_entries(self, snapshot: ViewerSnapshot) -> None:
        """Render a viewer snapshot into the frame list (rows, show-all
        toggle, current selection)."""
        self._entries.render_snapshot(snapshot)


#: Dark plot background (matching the ticket-04/06/09/10 plot panels).
_PANEL_BG = "#2b2b2b"

#: Minimum drift-canvas size (pixels) before the first real allocation.
_DRIFT_INITIAL_WIDTH = 480
_DRIFT_INITIAL_HEIGHT = 240

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


class DriftCanvas(FigureCanvasQTAgg):
    """The drift plot canvas: the pure-rendered PNG (matplotlib Agg ->
    :func:`~seestar_controller.astrometry.plot.render_drift_png`) blitted
    CONTAIN-fitted and centered on a
    :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` — the Qt
    counterpart of the GTK ``DrawingArea`` draw func. No mouse events (the
    GTK original's plot has none)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        self.figure = Figure(
            figsize=(DRIFT_WIDTH_PX / 100.0, DRIFT_HEIGHT_PX / 100.0), dpi=100
        )
        super().__init__(self.figure)
        self.setParent(parent)
        self.setMinimumSize(_DRIFT_INITIAL_WIDTH, _DRIFT_INITIAL_HEIGHT)
        self.figure.patch.set_facecolor(_PANEL_BG)
        self._pixmap: QPixmap | None = None

    def set_png(self, png: bytes) -> None:
        """Show the pure-rendered drift PNG (scaled to the allocation on the
        next paint)."""
        pixmap = QPixmap()
        pixmap.loadFromData(png, "PNG")
        self._pixmap = pixmap if not pixmap.isNull() else None
        self.update()

    def clear(self) -> None:
        """Remove the plot image (the placeholder text is painted)."""
        self._pixmap = None
        self.update()

    def paintEvent(self, event: Any) -> None:
        """Blit the drift PNG CONTAIN-fitted and centered (aspect preserved)."""
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor(_PANEL_BG))
            pixmap = self._pixmap
            width, height = self.width(), self.height()
            if pixmap is not None and width > 0 and height > 0:
                sw, sh = pixmap.width(), pixmap.height()
                if sw > 0 and sh > 0:
                    scale = min(width / sw, height / sh)
                    off_x = (width - sw * scale) / 2.0
                    off_y = (height - sh * scale) / 2.0
                    painter.setRenderHint(
                        QPainter.RenderHint.SmoothPixmapTransform, True
                    )
                    painter.drawPixmap(
                        QRectF(off_x, off_y, sw * scale, sh * scale),
                        pixmap,
                        QRectF(0.0, 0.0, float(sw), float(sh)),
                    )
                    return
            painter.setPen(QColor("#9a9996"))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "no drift plot rendered"
            )
        finally:
            painter.end()


class DriftPlotView(QWidget):
    """The drift plot of the Observe page: session dropdown + Refresh +
    Export PNG buttons on top, the RA/Dec-offset-vs-time plot below, and a
    status label — observing a
    :class:`~seestar_controller.astrometry.controller.DriftController`.

    - ``drift_controller`` — the pure-layer drift controller (the app's
      shared one, following the shared viewer controller); a fresh one is
      created when omitted, so the widget also works standalone;
    - ``invoke_on_main`` — marshals worker-thread completions onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        drift_controller: DriftController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if drift_controller is None:
            drift_controller = DriftController(invoke_on_main=invoke_on_main)
        self._controller = drift_controller
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._busy = False
        self._syncing = False  # guard against programmatic dropdown sync
        self._png_bytes: bytes = b""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # header row: heading + session dropdown + Refresh + Export PNG
        header = QHBoxLayout()
        heading = QLabel("Drift")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        self._session_dropdown = QComboBox()
        self._session_dropdown.setToolTip(
            "The session whose solved frames are plotted"
        )
        self._session_dropdown.setMinimumWidth(200)
        self._session_dropdown.currentIndexChanged.connect(self._on_session_selected)
        header.addWidget(self._session_dropdown)
        header.addStretch(1)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Recompute the drift series of the selected session"
        )
        self._refresh_button.clicked.connect(
            lambda _c=False: self._run_async(self._controller.refresh)
        )
        header.addWidget(self._refresh_button)
        self._export_button = QPushButton("Export PNG")
        self._export_button.setToolTip("Save the drift plot as a PNG file")
        self._export_button.clicked.connect(self._on_export_clicked)
        header.addWidget(self._export_button)
        layout.addLayout(header)

        # plot | placeholder
        self._canvas = DriftCanvas()
        self._placeholder_label = QLabel(
            "No drift to plot — select a session and press Refresh"
        )
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder_label.setStyleSheet("color: #9a9996;")
        self._placeholder_label.setWordWrap(True)
        self._stack = QStackedWidget()
        self._stack.addWidget(self._placeholder_label)  # index 0
        self._stack.addWidget(self._canvas)  # index 1
        self._stack.setCurrentIndex(0)
        self._stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        layout.addWidget(self._stack, stretch=1)

        # status label (summary / clean error)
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
    def controller(self) -> DriftController:
        """The pure-layer drift controller backing this view."""
        return self._controller

    @property
    def drift_controller(self) -> DriftController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def plot(self) -> DriftCanvas:
        """The drift-plot canvas."""
        return self._canvas

    @property
    def canvas(self) -> DriftCanvas:
        """Alias of :attr:`plot`."""
        return self._canvas

    @property
    def stack(self) -> QStackedWidget:
        """The plot/placeholder stack."""
        return self._stack

    @property
    def placeholder_label(self) -> QLabel:
        """The empty-state placeholder label."""
        return self._placeholder_label

    @property
    def status_label(self) -> QLabel:
        """The status label (summary / clean error)."""
        return self._status_label

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button."""
        return self._refresh_button

    @property
    def export_button(self) -> QPushButton:
        """The Export PNG button."""
        return self._export_button

    @property
    def session_dropdown(self) -> QComboBox:
        """The session dropdown."""
        return self._session_dropdown

    @property
    def session_ids(self) -> tuple[str, ...]:
        """The session ids in the dropdown, in row order."""
        return tuple(
            self._session_dropdown.itemText(index)
            for index in range(self._session_dropdown.count())
        )

    @property
    def png_bytes(self) -> bytes:
        """The current rendered PNG bytes (empty before the first render)."""
        return self._png_bytes

    @property
    def series(self) -> Any:
        """The current drift series (None when the last refresh failed)."""
        return self._controller.snapshot.series

    @property
    def busy(self) -> bool:
        """True while a worker-thread operation is running (committed when
        the work starts, in :meth:`_run_async`)."""
        return self._busy

    def export_png(self, path: str | Path) -> Path:
        """Write the current drift-plot PNG to ``path``; returns the
        :class:`~pathlib.Path`. Raises :class:`~.drift.DriftError` when
        nothing has been rendered yet."""
        if not self._png_bytes:
            raise DriftError(
                "nothing to export — the drift plot has not been rendered yet"
            )
        out = Path(path)
        out.write_bytes(self._png_bytes)
        return out

    # -- handlers -------------------------------------------------------------------------

    def _on_session_selected(self, index: int) -> None:
        """Session dropdown: select the session in the controller and refresh
        on a worker thread (guarded against programmatic sync)."""
        if self._syncing:
            return
        session_id = self._session_dropdown.itemText(index)
        if not session_id:
            return

        def work() -> None:
            self._controller.set_session(session_id)
            self._controller.refresh()

        self._run_async(work)

    def _on_export_clicked(self) -> None:
        """Export PNG button: a :class:`QFileDialog` save dialog; the chosen
        path is written via :meth:`export_png`."""
        session_id = self._controller.snapshot.session_id or "session"
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export drift plot PNG", f"drift-{session_id}.png", "PNG images (*.png)"
        )
        if not path:
            return
        try:
            out = self.export_png(path)
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._set_status(f"exported {out}", error=False)

    # -- worker thread ---------------------------------------------------------------------

    def _run_async(self, fn: Any) -> None:
        """Run ``fn`` on a daemon worker thread; the busy flag + the disabled
        Refresh button are committed HERE, when the work actually starts.
        The done callback comes back through :meth:`_marshal` (the
        destroyed-widget guard)."""
        if self._busy:
            return
        self._busy = True
        self._refresh_button.setEnabled(False)

        def work() -> None:
            try:
                fn()
            finally:
                self._marshal(self._on_work_done)

        threading.Thread(target=work, name="seestar-qt-drift", daemon=True).start()

    def _on_work_done(self) -> None:
        self._busy = False
        self._refresh_button.setEnabled(True)

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when the listener was
        called from a worker thread. The callback is wrapped in a
        ``try/except RuntimeError`` guard at EVERY call site, so a queued
        callback that outlives the widget (destroyed meanwhile) cannot crash
        the main loop (the ticket-05..10 review lesson)."""
        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("drift plot callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: DriftSnapshot) -> None:
        """Controller listener: render on the Qt main thread (notifications
        may come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy)."""
        self._controller.remove_listener(self._on_snapshot)

    def _render(self, snapshot: DriftSnapshot) -> None:
        """Render a frozen snapshot: the session dropdown (without
        re-triggering it), the plot (when a series is available) or the
        placeholder, and the status."""
        self._syncing = True
        try:
            self._session_dropdown.blockSignals(True)
            self._session_dropdown.clear()
            ids = [s.id for s in snapshot.sessions]
            self._session_dropdown.addItems(ids)
            if snapshot.session_id in ids:
                self._session_dropdown.setCurrentIndex(ids.index(snapshot.session_id))
            elif ids:
                self._session_dropdown.setCurrentIndex(len(ids) - 1)
        finally:
            self._session_dropdown.blockSignals(False)
            self._syncing = False
        if snapshot.series is not None:
            try:
                png = self._controller.render_png()
                self._png_bytes = png
                self._canvas.set_png(png)
                self._stack.setCurrentWidget(self._canvas)
                self._set_status(snapshot.status or "", error=False)
            except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
                self._show_placeholder(
                    "Drift plot unavailable",
                    f"{type(exc).__name__}: {exc}",
                    error=True,
                )
        else:
            self._show_placeholder(
                "No drift to plot — select a session and press Refresh",
                snapshot.error or snapshot.status or "",
                error=snapshot.error is not None,
            )

    def _show_placeholder(self, placeholder_text: str, status_text: str, *, error: bool) -> None:
        """Reset the render state and show the placeholder page + status."""
        self._png_bytes = b""
        self._canvas.clear()
        self._stack.setCurrentWidget(self._placeholder_label)
        self._placeholder_label.setText(placeholder_text)
        self._set_status(status_text, error=error)

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "AnnotatedImageView",
    "AstrometryPage",
    "DriftCanvas",
    "DriftPlotView",
]
