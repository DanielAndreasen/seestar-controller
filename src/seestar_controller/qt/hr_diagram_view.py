"""The H-R diagram page — the PySide6 port of
:mod:`seestar_controller.hr_diagram.view` (pyside6-migration ticket 09).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.hr_diagram` — :mod:`.core` / `.plot` /
`.isochrone` / `.export` / `.controller`) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable
(see ``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- the **diagram pages** (CMD / H-R) are rendered by the UNCHANGED pure
  :func:`~seestar_controller.hr_diagram.plot.render_diagram_png` (matplotlib
  Agg -> PNG bytes at the fixed render size) and blitted onto a
  :class:`HrDiagramCanvas` — a
  :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` whose
  ``paintEvent`` draws the PNG CONTAIN-fitted and centered (the Qt
  counterpart of the GTK ``DrawingArea`` draw func painting the cached cairo
  surface). The pages switch with a :class:`QTabWidget` (the Qt counterpart
  of the ``Gtk.StackSwitcher``);
- the **isochrone overlay** comes from the controller's snapshot
  (``snapshot.overlay``, drawn by the pure renderer);
- **zoom (wheel around the cursor) / pan (drag) / double-click reset**
  re-render the current page through the pure transform math
  (:func:`~seestar_controller.hr_diagram.plot.zoom_window_at` /
  :func:`~...plot.pan_window`), exactly like the GTK original: the canvas
  re-emits the matplotlib mouse events as Qt signals in LOGICAL widget
  pixels (matplotlib reports PHYSICAL pixels — the coords are scaled by
  ``1/devicePixelRatioF()``, the ticket-06 HiDPI nit applied here), the view
  maps widget px -> PNG px through the recorded draw transform, and the pure
  functions take PNG px against the fixed
  :class:`~seestar_controller.hr_diagram.plot.DiagramGeometry`;
- the **error-bar toggle** re-renders with the parallax-propagated magnitude
  errors (pure :class:`~...plot.DiagramModel` ``show_errors``);
- **click a diagram point** highlights the star (a ring on the diagram AND
  on the stack image), and **click the stack image** highlights the nearest
  crossmatched star on the diagram — the stack image (pure
  :func:`~...plot.render_stack_png`, markers at the crossmatch pixel
  positions) is shown on a :class:`StackImageCanvas` (an
  :class:`~seestar_controller.qt.viewer.ImageCanvas` emitting the click in
  image pixels), hit-tested with the pure
  :func:`~...plot.nearest_point_by_pixel`;
- **Export PNG** (the current page's PNG) / **Export CSV** (the cross-match
  table via the controller's
  :meth:`~seestar_controller.hr_diagram.controller.HrDiagramController.export_table`)
  use a :class:`QFileDialog` save dialog; the programmatic
  :meth:`HrDiagramView.export_png` / :meth:`HrDiagramView.export_csv` drive
  the same writes.

:class:`HrDiagramView` is a thin observer over the UNCHANGED pure
:class:`~seestar_controller.hr_diagram.controller.HrDiagramController` (the
app owns one shared instance, following the shared viewer controller; the
window passes it down via :func:`seestar_controller.qt.views.build_view`).

hr-workflow ticket 01 — the page drives the whole
stack -> cross-match -> diagram pipeline in place: the stack dropdown lists
ALL the project's frames (stacks first, each labeled with its cross-match
status); selecting a frame without a persisted cross-match shows an inline
prepare panel (match radius / Gaia G limit / "Cross-match with Gaia") that
runs a STANDALONE :class:`~seestar_controller.gaia.overlay.CrossmatchController`
(not the viewer-following shared one) on a worker thread and then refreshes
+ plots; the empty states are actionable ("Go to Stacking" switches to the
Image ▸ Stacking view via ``show_view`` — ui-layout ticket 06 retargeted
them from Projects).

hr-workflow ticket 02 — an isochrone row (log-age / [Fe/H] / distance-modulus
spins + a visibility checkbox) persists the project's isochrone params via
:meth:`~seestar_controller.hr_diagram.controller.HrDiagramController.set_isochrone_params`
on a worker thread, so the PARSEC overlay (cache-first, bundled fallback
offline) is drawn on both diagram pages — slide the age until the isochrone
matches the cluster sequence.

Long operations (Refresh, stack selection) run on a daemon worker thread
with the busy flag committed when the work starts; listener notifications
that arrive from a worker thread are marshalled onto the Qt main thread
through the injected ``invoke_on_main`` — a zero-timer WITH the
``QApplication`` as context object
(:func:`seestar_controller.qt.viewer.invoke_on_main`) — and every marshalled
callback is wrapped in a ``try/except RuntimeError`` guard inside
:meth:`HrDiagramView._marshal`, so a queued callback that outlives the widget
(destroyed meanwhile) cannot crash the main loop (the ticket-05/06/07/08
review lesson).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.gaia.matching import DEFAULT_MATCH_RADIUS_ARCSEC
from seestar_controller.gaia.overlay import (
    DEFAULT_G_LIMIT,
    MAX_G_LIMIT,
    MAX_MATCH_RADIUS_ARCSEC,
    MIN_G_LIMIT,
    MIN_MATCH_RADIUS_ARCSEC,
    CrossmatchController,
)
from seestar_controller.hr_diagram.controller import (
    HrDiagramController,
    HrDiagramSnapshot,
)
from seestar_controller.hr_diagram.core import HrError, HrPoint
from seestar_controller.hr_diagram.isochrone import (
    MAX_AGE_LOG,
    MAX_DIST_MOD,
    MAX_FEH,
    MIN_AGE_LOG,
    MIN_DIST_MOD,
    MIN_FEH,
)
from seestar_controller.hr_diagram.plot import (
    CMD,
    DEFAULT_HEIGHT_PX,
    DEFAULT_STACK_MAX_PX,
    DEFAULT_WIDTH_PX,
    HR,
    KINDS,
    ZOOM_FACTOR,
    DiagramGeometry,
    DiagramModel,
    DiagramWindow,
    full_window,
    nearest_point_by_pixel,
    pan_window,
    point_at,
    render_diagram_png,
    render_stack_png,
    stack_image_scale,
    zoom_window_at,
)

from .viewer import ImageCanvas, invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: The render size of the diagram pages (pixels) — the PNG is rendered at
#: exactly this size and scaled to the widget allocation when painted, so the
#: pure transform geometry (:class:`DiagramGeometry`) matches the PNG
#: pixel-for-pixel (the GTK original's convention).
PLOT_WIDTH_PX = DEFAULT_WIDTH_PX
PLOT_HEIGHT_PX = DEFAULT_HEIGHT_PX

#: The max long side (pixels) of the rendered stack image.
STACK_MAX_PX = DEFAULT_STACK_MAX_PX

#: Minimum canvas size (pixels) before the first real allocation.
INITIAL_PLOT_WIDTH = 480
INITIAL_PLOT_HEIGHT = 360

#: Default export file names.
EXPORT_PNG_NAME = "hr-diagram.png"
EXPORT_CSV_NAME = "crossmatch-table.csv"

#: Splitter sizes at construction (left pages / right stack image).
SPLITTER_SIZES = [560, 360]

#: Default isochrone panel values (used until persisted params exist) —
#: log10(age/yr) 9.0 = 1 Gyr, solar metallicity, zero distance modulus.
DEFAULT_AGE_LOG = 9.0
DEFAULT_FEH = 0.0
DEFAULT_DIST_MOD = 0.0

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}

#: Dark plot background (matching the ticket-04/06 plot panels).
_PANEL_BG = "#2b2b2b"


def qpixmap_from_png(png: bytes) -> QPixmap:
    """Build a :class:`QPixmap` from PNG bytes (``QPixmap.loadFromData`` —
    the Qt counterpart of the GTK PNG -> ``Gdk.Texture`` path)."""
    pixmap = QPixmap()
    pixmap.loadFromData(png, "PNG")
    return pixmap


class HrDiagramCanvas(FigureCanvasQTAgg):
    """One diagram page: the pure-rendered PNG (matplotlib Agg ->
    :func:`~seestar_controller.hr_diagram.plot.render_diagram_png`) blitted
    CONTAIN-fitted and centered, with the matplotlib mouse events re-emitted
    as Qt signals in LOGICAL widget pixels (y measured from the TOP, like
    :func:`~seestar_controller.hr_diagram.plot.data_to_screen`):

    - ``wheel_step(step, x, y)`` — a mouse-wheel step (``step > 0`` = scroll
      up = zoom in);
    - ``pan_delta(dx, dy)`` — a left-button drag delta (the content should
      follow the cursor);
    - ``picked(x, y, dblclick)`` — a left-button press (``dblclick`` for the
      double-click reset);
    - ``resized()`` — the canvas was resized.

    HiDPI: matplotlib's Qt backend reports mouse events in PHYSICAL pixels
    (``backend_qt`` multiplies by the device pixel ratio) while the pure
    geometry uses logical pixels — the event coords are scaled by
    ``1/devicePixelRatioF()`` in :meth:`_logical` (the ticket-06 review nit,
    applied here).
    """

    wheel_step = Signal(float, float, float)
    pan_delta = Signal(float, float)
    picked = Signal(float, float, bool)
    resized = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        self.figure = Figure(
            figsize=(PLOT_WIDTH_PX / 100.0, PLOT_HEIGHT_PX / 100.0), dpi=100
        )
        super().__init__(self.figure)
        self.setParent(parent)
        self.setMinimumSize(INITIAL_PLOT_WIDTH, INITIAL_PLOT_HEIGHT)
        self.figure.patch.set_facecolor(_PANEL_BG)
        self._pixmap: QPixmap | None = None
        #: The draw transform of the last paint: ``(scale, off_x, off_y)``
        #: mapping PNG pixels to logical widget pixels (identity before the
        #: first allocation, like the GTK original).
        self.draw_transform: tuple[float, float, float] = (1.0, 0.0, 0.0)
        self._drag_last: tuple[float, float] | None = None
        self.mpl_connect("scroll_event", self._on_scroll)
        self.mpl_connect("button_press_event", self._on_press)
        self.mpl_connect("motion_notify_event", self._on_motion)
        self.mpl_connect("button_release_event", self._on_release)

    # -- event translation (matplotlib physical px -> logical widget px) ---

    def _logical(self, event_x: float, event_y: float) -> tuple[float, float]:
        """Map a matplotlib event position (PHYSICAL pixels, y from the
        BOTTOM) to logical widget pixels (y from the TOP): scale by
        ``1/devicePixelRatioF()`` (HiDPI — the ticket-06 nit)."""
        dpr = self.devicePixelRatioF()
        if dpr <= 0.0:
            dpr = 1.0
        return float(event_x) / dpr, float(self.height()) - float(event_y) / dpr

    def _on_scroll(self, event: Any) -> None:
        step = float(getattr(event, "step", 0.0) or 0.0)
        if step == 0.0:
            return
        x, y = self._logical(float(event.x), float(event.y))
        self.wheel_step.emit(step, x, y)

    def _on_press(self, event: Any) -> None:
        if event.button != 1:
            return
        x, y = self._logical(float(event.x), float(event.y))
        self._drag_last = (x, y)
        self.picked.emit(x, y, bool(event.dblclick))

    def _on_motion(self, event: Any) -> None:
        if event.button != 1 or self._drag_last is None:
            return
        x, y = self._logical(float(event.x), float(event.y))
        last_x, last_y = self._drag_last
        dx, dy = x - last_x, y - last_y
        self._drag_last = (x, y)
        if dx == 0.0 and dy == 0.0:
            return
        self.pan_delta.emit(dx, dy)

    def _on_release(self, event: Any) -> None:
        if event.button == 1:
            self._drag_last = None

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self.resized.emit()

    # -- rendering ---------------------------------------------------------------

    def set_png(self, png: bytes) -> None:
        """Show the pure-rendered page PNG (scaled to the allocation on the
        next paint)."""
        pixmap = qpixmap_from_png(png)
        self._pixmap = pixmap if not pixmap.isNull() else None
        self.update()

    def clear(self) -> None:
        """Remove the page image (the placeholder text is painted)."""
        self._pixmap = None
        self.draw_transform = (1.0, 0.0, 0.0)
        self.update()

    def paintEvent(self, event: Any) -> None:
        """Blit the page PNG CONTAIN-fitted and centered (aspect preserved),
        recording the draw transform for the event handlers — the Qt
        counterpart of the GTK ``DrawingArea`` draw func."""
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
                    self.draw_transform = (scale, off_x, off_y)
                    painter.setRenderHint(
                        QPainter.RenderHint.SmoothPixmapTransform, True
                    )
                    painter.drawPixmap(
                        QRectF(off_x, off_y, sw * scale, sh * scale),
                        pixmap,
                        QRectF(0.0, 0.0, float(sw), float(sh)),
                    )
                    return
            self.draw_transform = (1.0, 0.0, 0.0)
            painter.setPen(QColor("#9a9996"))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "no diagram rendered"
            )
        finally:
            painter.end()


class StackImageCanvas(ImageCanvas):
    """The stack image with the cross-match markers: an
    :class:`~seestar_controller.qt.viewer.ImageCanvas` (zoom/pan) that
    re-emits a left-button press as ``picked(x, y)`` in IMAGE pixels (the
    scene coordinates of the pixmap — the rendered stack PNG's pixel grid,
    where the crossmatch ``x`` / ``y`` live after the marker scale)."""

    picked = Signal(float, float)

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self.mapToScene(event.position().toPoint())
            self.picked.emit(float(scene_pos.x()), float(scene_pos.y()))
        super().mousePressEvent(event)


class HrDiagramView(QWidget):
    """The H-R diagram page: the switchable CMD / H-R diagram pages of the
    selected cross-matched stack (pure-rendered PNGs on
    :class:`HrDiagramCanvas`, isochrone overlay, zoom/pan, the error-bar
    toggle, click-to-highlight in both directions) next to the stack image
    with the cross-match markers (:class:`StackImageCanvas`), plus the
    header controls (stack dropdown, Refresh, Error bars, Reset zoom,
    Export PNG/CSV) and a status label — observing an
    :class:`~seestar_controller.hr_diagram.controller.HrDiagramController`.

    Constructed with the shared controller (the app passes it; a fresh
    standalone one is created when omitted, so the widget also works
    alone). ``invoke_on_main`` marshals worker-thread listener notifications
    onto the Qt main thread (default:
    :func:`seestar_controller.qt.viewer.invoke_on_main` — a zero-timer WITH
    the ``QApplication`` as context object).
    """

    #: The pure-layer view id of this page.
    view_id = "hr-diagram"

    def __init__(
        self,
        hr_diagram_controller: HrDiagramController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        crossmatch_controller: CrossmatchController | None = None,
        show_view: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if hr_diagram_controller is None:
            hr_diagram_controller = HrDiagramController(invoke_on_main=invoke_on_main)
        self._controller = hr_diagram_controller
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._show_view = show_view
        # hr-workflow ticket 01: a STANDALONE cross-match controller (no viewer
        # attached — the shared app-level one follows the viewer's open frame
        # and would fight this page); its project is synced from the H-R
        # controller's project on every snapshot render.
        self._crossmatch = crossmatch_controller or CrossmatchController(
            invoke_on_main=self._invoke_on_main
        )
        self._cm_frame_id: int | None = None
        self._cm_error: str | None = None
        self._show_overlay = True
        self._iso_error: str | None = None
        self._fit_error: str | None = None
        self._last_params: Any = None
        # True while a spin-initiated persist run is in flight — the render
        # must not clobber the user's in-progress spin edits with the older
        # persisted params
        self._iso_pending = False
        self._main_thread_id = threading.get_ident()
        self._busy = False
        self._updating = False  # guard against programmatic signal loops

        # render state
        self._snapshot: HrDiagramSnapshot | None = None
        self._geom = DiagramGeometry(PLOT_WIDTH_PX, PLOT_HEIGHT_PX)
        self._windows: dict[str, DiagramWindow] = {
            kind: full_window(kind, ()) for kind in KINDS
        }
        self._points_by_kind: dict[str, tuple[HrPoint, ...]] = {CMD: (), HR: ()}
        self._point_ids: tuple[int, ...] = ()
        self._overlay_key: tuple[Any, ...] = ()
        self._show_errors = False
        self._highlighted: int | None = None
        self._png: dict[str, bytes] = {}
        self._stack_png = b""
        self._stack_marker_scale = 1.0
        self._stack_frame_ids: tuple[int, ...] = ()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)

        # header row: heading + stack dropdown + buttons
        header = QHBoxLayout()
        heading = QLabel("H-R diagram")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        self._stack_dropdown = QComboBox()
        self._stack_dropdown.setToolTip("The cross-matched stack to plot")
        self._stack_dropdown.setMinimumWidth(220)
        self._stack_dropdown.currentIndexChanged.connect(self._on_stack_selected)
        header.addWidget(self._stack_dropdown)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-read the project's cross-matched stacks from the store"
        )
        self._refresh_button.clicked.connect(self._on_refresh_clicked)
        header.addWidget(self._refresh_button)
        self._errors_button = QPushButton("Error bars")
        self._errors_button.setCheckable(True)
        self._errors_button.setToolTip(
            "Draw the parallax-propagated magnitude error bars"
        )
        self._errors_button.toggled.connect(self._on_errors_toggled)
        header.addWidget(self._errors_button)
        self._reset_button = QPushButton("Reset zoom")
        self._reset_button.setToolTip(
            "Show the full data range (double-click the plot does the same)"
        )
        self._reset_button.clicked.connect(lambda _c=False: self.reset_zoom())
        header.addWidget(self._reset_button)
        self._export_png_button = QPushButton("Export PNG")
        self._export_png_button.setToolTip(
            "Save the current diagram page as a PNG"
        )
        self._export_png_button.clicked.connect(self._on_export_png_clicked)
        header.addWidget(self._export_png_button)
        self._export_csv_button = QPushButton("Export CSV")
        self._export_csv_button.setToolTip("Save the cross-match table as a CSV")
        self._export_csv_button.clicked.connect(self._on_export_csv_clicked)
        header.addWidget(self._export_csv_button)
        header.addStretch(1)
        layout.addLayout(header)

        # prepare panel (hr-workflow ticket 01): shown when the selected
        # frame has no persisted Gaia cross-match yet — run the cross-match
        # right here instead of jumping to the Enhance view
        self._prepare_panel = QWidget()
        prepare = QHBoxLayout(self._prepare_panel)
        prepare.setContentsMargins(0, 0, 0, 0)
        self._prepare_label = QLabel("This frame has no Gaia cross-match yet")
        self._prepare_label.setStyleSheet("color: #9a9996;")
        prepare.addWidget(self._prepare_label)
        prepare.addWidget(QLabel("r (\u2033)"))
        self._radius_spin = QDoubleSpinBox()
        self._radius_spin.setToolTip("Match radius in arcseconds")
        self._radius_spin.setRange(MIN_MATCH_RADIUS_ARCSEC, MAX_MATCH_RADIUS_ARCSEC)
        self._radius_spin.setSingleStep(0.1)
        self._radius_spin.setDecimals(1)
        self._radius_spin.setValue(
            getattr(self._crossmatch, "radius_arcsec", None) or DEFAULT_MATCH_RADIUS_ARCSEC
        )
        prepare.addWidget(self._radius_spin)
        prepare.addWidget(QLabel("G <"))
        self._g_limit_spin = QDoubleSpinBox()
        self._g_limit_spin.setToolTip("Gaia G magnitude limit")
        self._g_limit_spin.setRange(MIN_G_LIMIT, MAX_G_LIMIT)
        self._g_limit_spin.setSingleStep(0.5)
        self._g_limit_spin.setDecimals(1)
        self._g_limit_spin.setValue(
            getattr(self._crossmatch, "g_limit", None) or DEFAULT_G_LIMIT
        )
        prepare.addWidget(self._g_limit_spin)
        self._crossmatch_button = QPushButton("Cross-match with Gaia")
        self._crossmatch_button.setToolTip(
            "Detect the sources on this frame, query Gaia DR3 around the field "
            "(cache-first), cross-match, save the table, then plot the diagram"
        )
        self._crossmatch_button.clicked.connect(self._on_crossmatch_clicked)
        prepare.addWidget(self._crossmatch_button)
        prepare.addStretch(1)
        self._prepare_panel.setVisible(False)
        layout.addWidget(self._prepare_panel)

        # isochrone overlay row (hr-workflow ticket 02): log-age / [Fe/H] /
        # distance-modulus spins persisted per project + a local visibility
        # checkbox — slide the age until the isochrone matches the sequence
        self._iso_panel = QWidget()
        iso = QHBoxLayout(self._iso_panel)
        iso.setContentsMargins(0, 0, 0, 0)
        self._iso_checkbox = QCheckBox("Isochrone")
        self._iso_checkbox.setChecked(True)
        self._iso_checkbox.setToolTip(
            "Overlay the isochrone for the parameters below (persisted per "
            "project; PARSEC fetch is disk-cached, bundled grid offline)"
        )
        self._iso_checkbox.toggled.connect(self._on_iso_toggled)
        iso.addWidget(self._iso_checkbox)
        iso.addWidget(QLabel("log(age/yr)"))
        self._age_spin = QDoubleSpinBox()
        self._age_spin.setToolTip("log10(age in years) — 6.0 .. 10.5")
        self._age_spin.setRange(MIN_AGE_LOG, MAX_AGE_LOG)
        self._age_spin.setSingleStep(0.05)
        self._age_spin.setDecimals(2)
        self._age_spin.setValue(DEFAULT_AGE_LOG)
        self._age_spin.valueChanged.connect(self._on_iso_changed)
        iso.addWidget(self._age_spin)
        iso.addWidget(QLabel("[Fe/H]"))
        self._feh_spin = QDoubleSpinBox()
        self._feh_spin.setToolTip("Metallicity [Fe/H]")
        self._feh_spin.setRange(MIN_FEH, MAX_FEH)
        self._feh_spin.setSingleStep(0.1)
        self._feh_spin.setDecimals(2)
        self._feh_spin.setValue(DEFAULT_FEH)
        self._feh_spin.valueChanged.connect(self._on_iso_changed)
        iso.addWidget(self._feh_spin)
        iso.addWidget(QLabel("dist mod"))
        self._dist_mod_spin = QDoubleSpinBox()
        self._dist_mod_spin.setToolTip("Distance modulus in mag")
        self._dist_mod_spin.setRange(MIN_DIST_MOD, MAX_DIST_MOD)
        self._dist_mod_spin.setSingleStep(0.1)
        self._dist_mod_spin.setDecimals(2)
        self._dist_mod_spin.setValue(DEFAULT_DIST_MOD)
        self._dist_mod_spin.valueChanged.connect(self._on_iso_changed)
        iso.addWidget(self._dist_mod_spin)
        self._fit_button = QPushButton("Fit isochrone")
        self._fit_button.setToolTip(
            "Grid-fit age / [Fe/H] / distance modulus of the bundled isochrone "
            "grid to the selected stack's member CMD points; persists the "
            "params and re-draws the overlay"
        )
        self._fit_button.clicked.connect(self._on_fit_clicked)
        iso.addWidget(self._fit_button)
        iso.addStretch(1)
        layout.addWidget(self._iso_panel)

        # body: the plot pages + the stack image, or the placeholder page
        # (hr-workflow ticket 01: actionable empty states; ui-layout ticket
        # 06: the shortcut retargets to the Image ▸ Stacking page)
        self._placeholder_label = QLabel("No project open")
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder_label.setStyleSheet("color: #9a9996;")
        self._placeholder_label.setWordWrap(True)
        self._goto_stacking_button = QPushButton("Go to Stacking")
        self._goto_stacking_button.setToolTip(
            "Switch to the Image ▸ Stacking view (stack a session's subs)"
        )
        self._goto_stacking_button.clicked.connect(self._on_goto_stacking)
        placeholder_page = QWidget()
        placeholder_layout = QVBoxLayout(placeholder_page)
        placeholder_layout.setContentsMargins(0, 0, 0, 0)
        placeholder_layout.addWidget(self._placeholder_label, stretch=1)
        placeholder_layout.addWidget(
            self._goto_stacking_button, alignment=Qt.AlignmentFlag.AlignHCenter
        )

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter

        # left: the CMD / H-R pages in a tab widget (the StackSwitcher port)
        self._pages = QTabWidget()
        self._plots: dict[str, HrDiagramCanvas] = {}
        for kind in KINDS:
            canvas = HrDiagramCanvas()
            self._pages.addTab(canvas, "CMD" if kind == CMD else "H-R")
            self._plots[kind] = canvas
        self._pages.setCurrentIndex(0)
        self._pages.currentChanged.connect(self._on_page_changed)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self._pages, stretch=1)
        splitter.addWidget(left)

        # right: the stack image with the cross-match markers
        self._stack_image = StackImageCanvas()
        splitter.addWidget(self._stack_image)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes(SPLITTER_SIZES)

        self._stack = QStackedWidget()
        self._stack.addWidget(placeholder_page)  # index 0
        self._stack.addWidget(splitter)  # index 1
        self._stack.setCurrentIndex(0)
        layout.addWidget(self._stack, stretch=1)

        # status label (counts / clean error)
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        # canvas events -> the pure zoom/pan/hit-test math
        for kind in KINDS:
            canvas = self._plots[kind]
            canvas.wheel_step.connect(
                lambda step, x, y, k=kind: self._on_wheel(k, step, x, y)
            )
            canvas.pan_delta.connect(lambda dx, dy, k=kind: self._on_pan(k, dx, dy))
            canvas.picked.connect(
                lambda x, y, dbl, k=kind: self._on_picked(k, x, y, dbl)
            )
        self._stack_image.picked.connect(self._on_image_picked)

        self._controller.add_listener(self._on_snapshot)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._render(self._controller.snapshot)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> HrDiagramController:
        """The pure-layer H-R diagram controller backing this view."""
        return self._controller

    @property
    def hr_diagram_controller(self) -> HrDiagramController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def hr_diagram_widget(self) -> HrDiagramView:
        """The page IS the widget (the GTK page wraps it; Qt does not need
        the extra layer)."""
        return self

    @property
    def stack(self) -> QStackedWidget:
        """The plot/placeholder stack."""
        return self._stack

    @property
    def pages(self) -> QTabWidget:
        """The CMD/H-R page tab widget (the current tab = the kind)."""
        return self._pages

    @property
    def placeholder_label(self) -> QLabel:
        """The empty-state placeholder label."""
        return self._placeholder_label

    @property
    def status_label(self) -> QLabel:
        """The status label (counts / clean error)."""
        return self._status_label

    @property
    def refresh_button(self) -> QPushButton:
        return self._refresh_button

    @property
    def reset_button(self) -> QPushButton:
        return self._reset_button

    @property
    def errors_button(self) -> QPushButton:
        """The checkable Error-bars toggle."""
        return self._errors_button

    @property
    def export_png_button(self) -> QPushButton:
        return self._export_png_button

    @property
    def export_csv_button(self) -> QPushButton:
        return self._export_csv_button

    @property
    def stack_dropdown(self) -> QComboBox:
        return self._stack_dropdown

    @property
    def crossmatch_controller(self) -> Any:
        """The standalone cross-match controller driving the prepare panel."""
        return self._crossmatch

    @property
    def prepare_panel(self) -> QWidget:
        """The inline cross-match panel (visible for an un-cross-matched
        selected frame)."""
        return self._prepare_panel

    @property
    def crossmatch_button(self) -> QPushButton:
        return self._crossmatch_button

    @property
    def radius_spin(self) -> QDoubleSpinBox:
        return self._radius_spin

    @property
    def g_limit_spin(self) -> QDoubleSpinBox:
        return self._g_limit_spin

    @property
    def goto_stacking_button(self) -> QPushButton:
        return self._goto_stacking_button

    @property
    def isochrone_panel(self) -> QWidget:
        """The isochrone overlay row."""
        return self._iso_panel

    @property
    def isochrone_checkbox(self) -> QCheckBox:
        return self._iso_checkbox

    @property
    def age_spin(self) -> QDoubleSpinBox:
        return self._age_spin

    @property
    def feh_spin(self) -> QDoubleSpinBox:
        return self._feh_spin

    @property
    def dist_mod_spin(self) -> QDoubleSpinBox:
        return self._dist_mod_spin

    @property
    def fit_button(self) -> QPushButton:
        return self._fit_button

    @property
    def busy(self) -> bool:
        """True while a worker-thread operation is running (committed when
        the work starts, in :meth:`_run_async`)."""
        return self._busy

    @property
    def kind(self) -> str:
        """The visible diagram page (:data:`~.plot.CMD` or :data:`~.plot.HR`)."""
        index = self._pages.currentIndex()
        if 0 <= index < len(KINDS):
            return KINDS[index]
        return CMD

    def plot(self, kind: str | None = None) -> HrDiagramCanvas:
        """The canvas of the ``kind`` page (default: the visible one)."""
        return self._plots[kind if kind is not None else self.kind]

    @property
    def stack_image(self) -> StackImageCanvas:
        """The stack-image canvas (markers + highlight ring)."""
        return self._stack_image

    def plot_window(self, kind: str | None = None) -> DiagramWindow:
        """The current view window of the ``kind`` page — named
        ``plot_window`` because ``QWidget.window()`` already exists (the
        ticket-06 lightcurve-view convention)."""
        return self._windows[kind if kind is not None else self.kind]

    def png_bytes(self, kind: str | None = None) -> bytes:
        """The rendered PNG bytes of the ``kind`` page (empty when none)."""
        return self._png.get(kind if kind is not None else self.kind, b"")

    @property
    def stack_png_bytes(self) -> bytes:
        """The rendered stack-image PNG bytes (empty when none)."""
        return self._stack_png

    @property
    def selected_source_id(self) -> int | None:
        """The highlighted star's ``source_id`` (None when none)."""
        return self._highlighted

    @property
    def show_errors(self) -> bool:
        """Whether the error bars are drawn."""
        return self._show_errors

    def set_kind(self, kind: str) -> None:
        """Switch the visible diagram page to ``kind`` (CMD / HR)."""
        if kind not in KINDS:
            raise HrError(
                f"unknown diagram kind {kind!r} — valid: {', '.join(KINDS)}"
            )
        self._pages.setCurrentIndex(KINDS.index(kind))

    def reset_zoom(self, kind: str | None = None) -> DiagramWindow:
        """Reset the view window of ``kind`` (default: the visible page) to
        the full data range; re-renders and returns the window."""
        target = kind if kind is not None else self.kind
        overlay = self._visible_overlay()
        self._windows[target] = full_window(
            target, self._points_by_kind[target], overlay=overlay
        )
        self._render_page(target)
        return self._windows[target]

    def point_at(self, x: float, y: float, kind: str | None = None) -> HrPoint | None:
        """The diagram point within the hit radius of the WIDGET pixel
        ``(x, y)`` on the ``kind`` page (default: visible), or None — the
        hit-test of the click-to-highlight gesture (widget coords are mapped
        to the PNG pixel space first)."""
        target = kind if kind is not None else self.kind
        px, py = self._to_png_coords(x, y, target)
        return point_at(
            self._windows[target],
            self._geom,
            target,
            self._points_by_kind[target],
            px,
            py,
        )

    def select_point(self, source_id: int | None) -> None:
        """Highlight the star with ``source_id`` on both the diagram and the
        stack image (None clears the highlight); re-renders."""
        if source_id is not None and (
            isinstance(source_id, bool) or not isinstance(source_id, int)
        ):
            raise HrError(f"source_id must be an int or None, got {source_id!r}")
        self._highlighted = source_id
        for kind in KINDS:
            self._render_page(kind)
        self._render_stack_image()
        if source_id is not None:
            self._set_status(f"highlighted star {source_id}", error=False)

    def stack_image_point_at(self, x: float, y: float) -> HrPoint | None:
        """The crossmatched star nearest to the stack-PNG pixel ``(x, y)``
        (within the hit radius), or None — the hit-test of the image-click
        gesture. The click position is mapped to the PNG pixel grid by
        :class:`StackImageCanvas` (scene coords); the original image pixels
        (where the crossmatch ``x`` / ``y`` live) are recovered by dividing
        by the marker scale."""
        if not self._snapshot or not self._snapshot.image_size:
            return None
        scale = self._stack_marker_scale
        if scale <= 0:
            return None
        return nearest_point_by_pixel(
            self._points_by_kind[CMD], x / scale, y / scale
        )

    def export_png(self, path: str | Path) -> Path:
        """Write the current page's rendered PNG to ``path``; returns the
        :class:`~pathlib.Path`. Raises :class:`HrError` when nothing has been
        rendered yet."""
        png = self.png_bytes()
        if not png:
            raise HrError("nothing to export — no diagram has been rendered yet")
        out = Path(path)
        out.write_bytes(png)
        return out

    def export_csv(self, path: str | Path) -> Path:
        """Write the selected stack's cross-match table as a CSV to ``path``
        (via the controller); returns the :class:`~pathlib.Path`. Raises
        :class:`HrError` when no stack is selected."""
        return self._controller.export_table(path)

    # -- events ------------------------------------------------------------------------

    def _on_refresh_clicked(self) -> None:
        """Refresh button: re-read the store on a worker thread (the
        controller notifies -> render)."""
        self._run_async(lambda: self._controller.refresh())

    def _on_stack_selected(self, index: int) -> None:
        """Stack dropdown: select the chosen frame (any kind — a frame
        without a cross-match table shows the prepare panel) on a worker
        thread."""
        if self._updating:
            return
        if index < 0 or index >= len(self._stack_frame_ids):
            return
        frame_id = self._stack_frame_ids[index]
        self._run_async(lambda: self._controller.select_stack(frame_id))

    def _on_goto_stacking(self) -> None:
        """"Go to Stacking" button: switch the app window to the Image ▸
        Stacking view (via the injected ``show_view``) — ui-layout ticket
        06 retargeted the empty states from Projects."""
        if self._show_view is not None:
            self._show_view("stacking")

    def _on_crossmatch_clicked(self) -> None:
        """Cross-match button (prepare panel): run the Gaia cross-match on the
        selected frame on a worker thread via the standalone cross-match
        controller, then refresh + plot the diagram."""
        index = self._stack_dropdown.currentIndex()
        if index < 0 or index >= len(self._stack_frame_ids):
            return
        frame_id = self._stack_frame_ids[index]
        self._cm_frame_id = frame_id
        self._cm_error = None
        radius = self._radius_spin.value()
        g_limit = self._g_limit_spin.value()

        def work() -> None:
            try:
                self._crossmatch.select_stack(frame_id)
                snapshot = self._crossmatch.run_crossmatch(
                    radius_arcsec=radius, g_limit=g_limit
                )
                self._cm_error = snapshot.error
            except Exception as exc:  # surfaced in the status, never crash  # noqa: BLE001
                self._cm_error = f"{type(exc).__name__}: {exc}"

        self._run_async(work, on_done=self._on_crossmatch_done)

    def _on_crossmatch_done(self) -> None:
        """The cross-match worker finished: on success refresh the H-R
        controller (the frame now has a persisted table) and re-select it
        so the diagram plots immediately; on failure show the error (with a
        solve hint when the frame has no WCS)."""
        frame_id = self._cm_frame_id
        if self._cm_error is not None:
            hint = (
                " — solve the frame first (Enhance view, Solve panel)"
                if "wcs" in self._cm_error.lower()
                else ""
            )
            self._set_status(f"cross-match failed: {self._cm_error}{hint}", error=True)
            return
        self._set_status("cross-match saved — plotting…", error=False)

        def work() -> None:
            self._controller.refresh_stacks()
            if frame_id is not None:
                self._controller.select_stack(frame_id)

        self._run_async(work)

    def _on_iso_toggled(self, checked: bool) -> None:
        """Isochrone checkbox: toggle the overlay locally (no store write);
        the windows reset to the full range of the VISIBLE content (data +
        overlay when shown, data only when hidden — hr-workflow ticket 04)."""
        self._show_overlay = checked
        snapshot = self._snapshot
        overlay = snapshot.overlay if (checked and snapshot is not None) else ()
        if snapshot is not None and self._point_ids:
            self._overlay_key = overlay
            for kind in KINDS:
                self._windows[kind] = full_window(
                    kind, self._points_by_kind[kind], overlay=overlay
                )
        for kind in KINDS:
            self._render_page(kind)

    def _on_iso_changed(self, *_args: Any) -> None:
        """A param spin changed: persist the params + rebuild the overlay on a
        worker thread (the isochrone fetch may hit the network —
        cache-first, bundled fallback offline)."""
        if self._updating or self._controller.project is None:
            return
        age = self._age_spin.value()
        feh = self._feh_spin.value()
        dm = self._dist_mod_spin.value()
        self._iso_error = None
        self._iso_pending = True

        def work() -> None:
            try:
                self._controller.set_isochrone_params(age, feh, dm)
            except Exception as exc:  # surfaced in the status, never crash  # noqa: BLE001
                self._iso_error = f"{type(exc).__name__}: {exc}"

        self._run_async(work, on_done=self._on_iso_done)

    def _on_fit_clicked(self) -> None:
        """Fit isochrone button: grid-fit age/[Fe/H]/dist-mod to the selected
        stack's CMD points on a worker thread; the fitted params persist and
        the overlay + spins follow via the snapshot render."""
        if self._controller.project is None:
            return
        self._fit_error = None

        def work() -> None:
            try:
                self._controller.fit_isochrone()
            except Exception as exc:  # surfaced in the status, never crash  # noqa: BLE001
                self._fit_error = f"{type(exc).__name__}: {exc}"

        self._run_async(work, on_done=self._on_fit_done)

    def _on_fit_done(self) -> None:
        if self._fit_error is not None:
            self._set_status(f"isochrone fit failed: {self._fit_error}", error=True)

    def _on_iso_done(self) -> None:
        if self._iso_error is not None:
            self._iso_pending = False
            self._set_status(f"isochrone failed: {self._iso_error}", error=True)
            return
        # a spin tick that arrived while a previous run was busy was dropped —
        # re-apply if the spins still differ from the persisted params
        params = self._controller.snapshot.params
        if params is not None and (
            params.age != self._age_spin.value()
            or params.feh != self._feh_spin.value()
            or params.dist_mod != self._dist_mod_spin.value()
        ):
            self._on_iso_changed()
        else:
            self._iso_pending = False

    def _on_errors_toggled(self, checked: bool) -> None:
        """Error-bar toggle: re-render both pages with/without the
        parallax-propagated magnitude errors."""
        self._show_errors = checked
        for kind in KINDS:
            self._render_page(kind)

    def _on_page_changed(self, _index: int) -> None:
        """The CMD/H-R tab changed: repaint the newly visible canvas (its
        draw transform is refreshed on paint)."""
        self.plot().update()

    def _on_export_png_clicked(self) -> None:
        """Export PNG button: a :class:`QFileDialog` save dialog; the chosen
        path is written via :meth:`export_png`."""
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export diagram PNG", EXPORT_PNG_NAME
        )
        if path:
            self._do_export_png(path)

    def _do_export_png(self, path: str) -> None:
        try:
            written = self.export_png(path)
        except (HrError, OSError) as exc:
            self._set_status(f"export failed: {exc}", error=True)
            return
        self._set_status(f"exported {written}", error=False)

    def _on_export_csv_clicked(self) -> None:
        """Export CSV button: a :class:`QFileDialog` save dialog for the
        cross-match table."""
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export cross-match CSV", EXPORT_CSV_NAME
        )
        if path:
            self._do_export_csv(path)

    def _do_export_csv(self, path: str) -> None:
        try:
            written = self.export_csv(path)
        except (HrError, OSError) as exc:
            self._set_status(f"export failed: {exc}", error=True)
            return
        self._set_status(f"exported {written}", error=False)

    def _on_wheel(self, kind: str, step: float, x: float, y: float) -> None:
        """Wheel = zoom around the cursor (scroll up, ``step > 0``, zooms
        in); the data point under the cursor stays fixed (pure math)."""
        if not self._points_by_kind[kind]:
            return
        px, py = self._to_png_coords(x, y, kind)
        self._windows[kind] = zoom_window_at(
            self._windows[kind], self._geom, px, py, ZOOM_FACTOR**step
        )
        self._render_page(kind)

    def _on_pan(self, kind: str, dx: float, dy: float) -> None:
        """Drag = pan: the content follows the cursor (pure math; the widget
        delta is mapped to PNG pixels through the draw transform)."""
        if not self._points_by_kind[kind]:
            return
        scale = self._plots[kind].draw_transform[0]
        if scale <= 0:
            return
        self._windows[kind] = pan_window(
            self._windows[kind], self._geom, dx / scale, dy / scale
        )
        self._render_page(kind)

    def _on_picked(self, kind: str, x: float, y: float, dblclick: bool) -> None:
        """Single click on a diagram point highlights the star (on the diagram
        AND on the stack image); double-click resets the zoom of the page."""
        if dblclick:
            self.reset_zoom(kind)
            return
        point = self.point_at(x, y, kind)
        if point is None:
            return
        self.select_point(point.source_id)

    def _on_image_picked(self, x: float, y: float) -> None:
        """Click on the stack image (``x`` / ``y`` in stack-PNG pixels)
        highlights the nearest crossmatched star on the diagram."""
        point = self.stack_image_point_at(x, y)
        if point is None:
            return
        self.select_point(point.source_id)

    # -- worker thread ---------------------------------------------------------------------

    def _run_async(self, fn: Any, on_done: Any = None) -> None:
        """Run ``fn`` on a daemon worker thread; the busy flag + the disabled
        Refresh button are committed HERE, when the work actually starts.
        The controller marshals the store calls + notifications through its
        ``invoke_on_main``; the done callback (plus the optional ``on_done``)
        comes back through :meth:`_marshal` (the destroyed-widget guard)."""
        if self._busy:
            return
        self._busy = True
        self._refresh_button.setEnabled(False)

        def work() -> None:
            try:
                fn()
            except Exception as exc:  # surfaced via the snapshot, never crash  # noqa: BLE001
                logger.info("hr-diagram operation failed: %s", exc)
            finally:
                self._marshal(lambda: self._on_work_done(on_done))

        threading.Thread(target=work, name="seestar-qt-hr-diagram", daemon=True).start()

    def _on_work_done(self, on_done: Any = None) -> None:
        self._busy = False
        self._refresh_button.setEnabled(True)
        if on_done is not None:
            on_done()

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, render: Callable[[], None]) -> None:
        """Run ``render`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when the listener was
        called from a worker thread. The callback is wrapped in a
        ``try/except RuntimeError`` guard at EVERY call site, so a queued
        callback that outlives the widget (destroyed meanwhile) cannot crash
        the main loop (the ticket-05/06/07/08 review lesson)."""
        def run() -> None:
            try:
                render()
            except RuntimeError:
                logger.debug("hr-diagram callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: HrDiagramSnapshot) -> None:
        """Controller listener: render on the Qt main thread (notifications
        may come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy)."""
        self._controller.remove_listener(self._on_snapshot)

    def _render(self, snapshot: HrDiagramSnapshot) -> None:
        """Render a frozen snapshot: update the stack dropdown, the points,
        reset the windows when the data changed (the render key: the point
        ids), re-render both pages + the stack image, switch plot/placeholder,
        and update the status."""
        self._snapshot = snapshot
        ids = tuple(p.source_id for p in snapshot.cmd)
        overlay = snapshot.overlay if self._show_overlay else ()
        if ids != self._point_ids or overlay != self._overlay_key:
            # the data or the visible overlay changed: reset the windows to
            # the full range of BOTH (the overlay's giant/asymptotic branch
            # included — hr-workflow ticket 04)
            self._point_ids = ids
            self._overlay_key = overlay
            for kind in KINDS:
                self._windows[kind] = full_window(
                    kind, self._points_for(snapshot, kind), overlay=overlay
                )
        self._points_by_kind = {
            kind: self._points_for(snapshot, kind) for kind in KINDS
        }

        # keep the standalone cross-match controller on the same project
        # (hr-workflow ticket 01)
        project = self._controller.project
        if project is not getattr(self._crossmatch, "project", None):
            self._crossmatch.set_project(project)

        # the isochrone spins follow the persisted params when they changed —
        # unless a spin-initiated persist run is in flight (then the spins are
        # the newer source of truth and must not be clobbered)
        if snapshot.params is not self._last_params:
            self._last_params = snapshot.params
            if not self._iso_pending:
                self._updating = True
                try:
                    if snapshot.params is not None:
                        self._age_spin.setValue(snapshot.params.age)
                        self._feh_spin.setValue(snapshot.params.feh)
                        self._dist_mod_spin.setValue(snapshot.params.dist_mod)
                finally:
                    self._updating = False

        # the stack dropdown: one row per project frame (stacks first),
        # each labeled with its cross-match status (hr-workflow ticket 01)
        self._updating = True
        try:
            self._stack_dropdown.blockSignals(True)
            self._stack_dropdown.clear()
            matched = {s.frame_id: s for s in snapshot.stacks}
            self._stack_frame_ids = tuple(f.id for f in snapshot.frames)
            for frame in snapshot.frames:
                label = f"{frame.utc} — {frame.target or 'no target'} [{frame.kind}]"
                if frame.id in matched:
                    s = matched[frame.id]
                    label += f" · {s.matched_count}/{s.row_count} matched"
                else:
                    label += " · not cross-matched"
                self._stack_dropdown.addItem(label, frame.id)
            if snapshot.frame_id is not None and snapshot.frame_id in self._stack_frame_ids:
                self._stack_dropdown.setCurrentIndex(
                    self._stack_frame_ids.index(snapshot.frame_id)
                )
            else:
                self._stack_dropdown.setCurrentIndex(-1)
        finally:
            self._stack_dropdown.blockSignals(False)
            self._updating = False

        crossmatched_ids = {s.frame_id for s in snapshot.stacks}
        if snapshot.project_name is None:
            self._show_placeholder(
                "No project open — open or create one in the Projects view, "
                "then stack its subs in Image ▸ Stacking.",
                goto=True,
            )
        elif not snapshot.frames:
            self._show_placeholder(
                "No frames in this project yet — capture a session in the "
                "Plan view, or stack a session's subs in Image ▸ Stacking "
                "(Stack subs).",
                goto=True,
            )
        else:
            self._stack.setCurrentIndex(1)
            for kind in KINDS:
                self._render_page(kind)
            self._render_stack_image()
            # the prepare panel shows exactly when the selected frame has no
            # persisted cross-match table yet
            self._prepare_panel.setVisible(
                snapshot.frame_id is not None and snapshot.frame_id not in crossmatched_ids
            )
            if snapshot.frame_id is None and self._stack_frame_ids:
                # nothing selected yet: auto-select the first cross-matched
                # frame, else the first frame (which then shows the prepare
                # panel)
                target = next(
                    (fid for fid in self._stack_frame_ids if fid in crossmatched_ids),
                    self._stack_frame_ids[0],
                )
                self._run_async(lambda: self._controller.select_stack(target))

        if snapshot.error is not None:
            self._set_status(snapshot.error, error=True)
        elif snapshot.status is not None:
            fit = f" · {snapshot.fit_status}" if snapshot.fit_status else ""
            self._set_status(
                f"{snapshot.stack_label or ''} — {snapshot.status}{fit} — scroll to "
                "zoom, drag to pan, double-click to reset, click a point to "
                "highlight the star",
                error=False,
            )

    def _points_for(self, snapshot: HrDiagramSnapshot, kind: str) -> tuple[HrPoint, ...]:
        return snapshot.cmd if kind == CMD else snapshot.hr

    def _visible_overlay(self) -> tuple[Any, ...]:
        """The overlay points currently shown (empty when the isochrone
        checkbox is off) — included in the full-window computation so the
        giant / asymptotic branch is not clipped (hr-workflow ticket 04)."""
        snapshot = self._snapshot
        if snapshot is None or not self._show_overlay:
            return ()
        return snapshot.overlay

    def _show_placeholder(self, text: str, *, goto: bool = False) -> None:
        self._png = {}
        for kind in KINDS:
            self._plots[kind].clear()
        self._stack_png = b""
        self._stack_image.clear()
        self._stack_marker_scale = 1.0
        self._prepare_panel.setVisible(False)
        self._stack.setCurrentIndex(0)
        self._placeholder_label.setText(text)
        self._goto_stacking_button.setVisible(goto)
        self._set_status(text, error=False)

    # -- rendering ---------------------------------------------------------------------------

    def _render_page(self, kind: str) -> None:
        """Render one diagram page to PNG bytes (matplotlib Agg, the pure
        :func:`~seestar_controller.hr_diagram.plot.render_diagram_png`) and
        hand them to the canvas. Any failure clears the page."""
        snapshot = self._snapshot
        if snapshot is None or snapshot.frame_id is None:
            return
        points = self._points_by_kind.get(kind, ())
        if not points:
            self._png[kind] = b""
            self._plots[kind].clear()
            return
        try:
            model = DiagramModel(
                kind=kind,
                points=points,
                overlay=snapshot.overlay if self._show_overlay else (),
                show_errors=self._show_errors,
                highlighted=self._highlighted,
                title=snapshot.stack_label or "",
            )
            png = render_diagram_png(
                model, self._windows[kind], width_px=PLOT_WIDTH_PX, height_px=PLOT_HEIGHT_PX
            )
        except Exception as exc:  # shown inline, never crash the view  # noqa: BLE001
            self._set_status(f"render failed: {type(exc).__name__}: {exc}", error=True)
            return
        self._png[kind] = png
        self._plots[kind].set_png(png)

    def _render_stack_image(self) -> None:
        """Render the stack image with the cross-match markers + the highlight
        ring (pure :func:`~seestar_controller.hr_diagram.plot.render_stack_png`)."""
        snapshot = self._snapshot
        if snapshot is None or snapshot.image is None or snapshot.image_size is None:
            self._stack_png = b""
            self._stack_image.clear()
            self._stack_marker_scale = 1.0
            return
        try:
            png = render_stack_png(
                snapshot.image,
                self._points_by_kind.get(CMD, ()),
                self._highlighted,
                max_size=STACK_MAX_PX,
            )
        except Exception as exc:  # shown inline, never crash the view  # noqa: BLE001
            self._set_status(
                f"stack render failed: {type(exc).__name__}: {exc}", error=True
            )
            return
        self._stack_png = png
        pixmap = qpixmap_from_png(png)
        if pixmap.isNull():
            self._stack_image.clear()
            return
        self._stack_image.set_pixmap(pixmap)
        self._stack_marker_scale = stack_image_scale(snapshot.image_size, STACK_MAX_PX)

    def _to_png_coords(self, x: float, y: float, kind: str) -> tuple[float, float]:
        """Map logical widget pixel coords of the ``kind`` page to PNG pixel
        coords (the inverse of the canvas draw transform; identity before
        the first paint)."""
        scale, off_x, off_y = self._plots[kind].draw_transform
        if scale <= 0:
            return x, y
        return (x - off_x) / scale, (y - off_y) / scale

    # -- status ------------------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "HrDiagramCanvas",
    "HrDiagramView",
    "StackImageCanvas",
    "qpixmap_from_png",
]
