"""The Lightcurve page — the PySide6 port of the analysis widgets
:mod:`seestar_controller.analysis.lightcurve_view` (the mag-vs-JD plot +
per-frame table with outlier flagging) and the page composition of
:mod:`seestar_controller.ui.views`' Lightcurve view (pyside6-migration
ticket 06; the period-analysis panel itself is ported in
:mod:`seestar_controller.qt.period_view`; the session-quality section of
the same GTK page is ported in :mod:`seestar_controller.qt.quality_view`
— pyside6-migration ticket 07).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.analysis.lightcurve` / `.fold` / `.periodogram` /
`.export`) or eagerly by the package ``__init__`` — the pure layer stays
toolkit-free and headless-testable (see ``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- the **plot** is a matplotlib
  :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` (Qt has no
  chart widget — the ticket-04 precedent in
  :mod:`seestar_controller.qt.results_view`): mag vs JD with **one color per
  session** (the deterministic palette of the pure layer) plus a **legend**,
  **error bars** per point, **excluded points in red**, and the **inverted
  mag axis** (brighter at the top). The axes rectangle is pinned to the pure
  :class:`~seestar_controller.analysis.lightcurve.PlotGeometry` margins, so
  the pure :func:`~seestar_controller.analysis.lightcurve.data_to_screen`
  maps data points to widget pixels EXACTLY — the zoom/pan/hit-test math is
  the unchanged pure transform functions
  (:func:`~seestar_controller.analysis.lightcurve.zoom_window_at` /
  :func:`~seestar_controller.analysis.lightcurve.pan_window`), fed by the
  canvas's mouse events (wheel = zoom around the cursor, drag = pan,
  double-click = reset to :func:`~...lightcurve.full_window`);
- the **per-frame table** is a :class:`QTableWidget` (jd/utc, mag, mag_err,
  an "excluded" checkbox column — one row per lightcurve point); clicking a
  row toggles the outlier flag, clicking the checkbox sets it, both via
  :meth:`~seestar_controller.analysis.lightcurve.LightcurveController.toggle_excluded`
  / :meth:`~...LightcurveController.set_excluded` (the store write + refresh;
  the point is then drawn red). The plot's single-click hit-test
  (:meth:`LightcurveView.point_at`) does the same for the canvas;
- the **header row** carries the heading, a **Refresh** button (re-reads the
  store) and a **Reset zoom** button;
- an **empty-state placeholder**: a :class:`QStackedWidget` switches between
  the plot and a centered label when there is no project or no measurements
  yet;
- the page (:class:`LightcurvePage`) adds the ticket-04 **Export CSV** /
  **Export folded CSV** toolbar (a :class:`QFileDialog` save dialog; the pure
  :mod:`seestar_controller.analysis.export` writes the file) on top of the
  lightcurve panel and the period panel.

:class:`LightcurveView` is a thin observer over the pure
:class:`~seestar_controller.analysis.lightcurve.LightcurveController` (the
app owns one shared instance, following the shared viewer controller's
project; the window passes it down via
:func:`seestar_controller.qt.views.build_view`). Listener notifications that
arrive from a worker thread are marshalled onto the Qt main thread through
the injected ``invoke_on_main`` — a zero-timer WITH the ``QApplication`` as
context object (:func:`seestar_controller.qt.viewer.invoke_on_main`, the
same pattern as :func:`seestar_controller.qt.app.invoke_on_main`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.analysis.export import (
    FOLDED_CSV_FILE,
    AnalysisError,
    ExportError,
    export_folded_csv,
    export_lightcurve_csv,
)
from seestar_controller.analysis.lightcurve import (
    AXIS_COLOR,
    EXCLUDED_COLOR,
    ZOOM_FACTOR,
    LightcurveController,
    LightcurveError,
    LightcurvePoint,
    LightcurveSnapshot,
    PlotGeometry,
    PlotWindow,
    data_to_screen,
    full_window,
    pan_window,
    session_color,
    zoom_window_at,
)
from seestar_controller.store.csv_export import (
    CSV_FILE as LIGHTCURVE_CSV_FILE,
)

from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructors take an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: Minimum canvas size (pixels) — the geometry used by the zoom/pan/hit-test
#: handlers until the widget is shown and resized to its real size.
INITIAL_PLOT_WIDTH = 400
INITIAL_PLOT_HEIGHT = 260

#: Hit-test radius (pixels) around a data point for the click-to-toggle
#: outlier gesture (the GTK original's constant).
POINT_HIT_RADIUS_PX = 6.0

#: Item-data role carrying the measurement id on a table row.
_ROLE_MEASUREMENT_ID = int(Qt.ItemDataRole.UserRole)

#: Table columns.
_COL_JD = 0
_COL_MAG = 1
_COL_ERR = 2
_COL_EXCLUDED = 3

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}

#: Dark plot styling (matching the ticket-04 results panel).
_PANEL_BG = "#2b2b2b"


def _style_axes(ax: Any) -> None:
    """Apply the dark theme to a freshly cleared axes."""
    ax.set_facecolor(_PANEL_BG)
    ax.tick_params(colors=AXIS_COLOR, labelsize=8)
    for spine in ax.spines.values():
        spine.set_color(AXIS_COLOR)


class AnalysisPlotCanvas(FigureCanvasQTAgg):
    """A matplotlib canvas whose axes rectangle is pinned to a pure
    :class:`~seestar_controller.analysis.lightcurve.PlotGeometry`, so the
    pure data<->screen transforms map data to widget pixels exactly.

    Mouse events are re-emitted as Qt signals in WIDGET pixel coordinates
    (y measured from the TOP, like :func:`~...lightcurve.data_to_screen`):

    - ``wheel_step(step, x, y)`` — a mouse-wheel step over the axes
      (``step > 0`` = scroll up = zoom in);
    - ``pan_delta(dx, dy)`` — a left-button drag delta (the content should
      follow the cursor);
    - ``picked(x, y, dblclick)`` — a left-button press (``dblclick`` for the
      double-click reset);
    - ``resized()`` — the canvas was resized (re-pin the axes rectangle).
    """

    wheel_step = Signal(float, float, float)
    pan_delta = Signal(float, float)
    picked = Signal(float, float, bool)
    resized = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        self.figure = Figure(figsize=(5.0, 3.2))
        super().__init__(self.figure)
        self.setParent(parent)
        self.setMinimumSize(INITIAL_PLOT_WIDTH, INITIAL_PLOT_HEIGHT)
        self.figure.patch.set_facecolor(_PANEL_BG)
        self.axes = self.figure.add_subplot(111)
        _style_axes(self.axes)
        self._drag_last: tuple[float, float] | None = None
        self.mpl_connect("scroll_event", self._on_scroll)
        self.mpl_connect("button_press_event", self._on_press)
        self.mpl_connect("motion_notify_event", self._on_motion)
        self.mpl_connect("button_release_event", self._on_release)

    # -- event translation (matplotlib display coords -> widget coords) ------

    def _y_top(self, event_y: float) -> float:
        """Widget-pixel y (from the top) of a matplotlib event y (from the
        bottom)."""
        return float(self.height()) - float(event_y)

    def _on_scroll(self, event: Any) -> None:
        if event.inaxes is not self.axes:
            return
        step = float(getattr(event, "step", 0.0) or 0.0)
        if step == 0.0:
            return
        self.wheel_step.emit(step, float(event.x), self._y_top(event.y))

    def _on_press(self, event: Any) -> None:
        if event.button != 1:
            return
        self._drag_last = (float(event.x), float(event.y))
        self.picked.emit(float(event.x), self._y_top(event.y), bool(event.dblclick))

    def _on_motion(self, event: Any) -> None:
        if event.button != 1 or self._drag_last is None:
            return
        last_x, last_y = self._drag_last
        dx = float(event.x) - last_x
        dy = last_y - float(event.y)  # widget y grows downward
        self._drag_last = (float(event.x), float(event.y))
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

    def apply_view(
        self,
        window: PlotWindow,
        geom: PlotGeometry,
        *,
        ytick_format: Callable[[float], str] | None = None,
    ) -> None:
        """Pin the axes rectangle to ``geom`` and apply ``window`` as the
        axis limits (the y axis inverted: ``window.mag_min`` — the brighter
        end — at the TOP, matching the pure transforms). ``ytick_format``
        optionally formats the 5 y tick labels (the periodogram plot negates
        them back to power). Redraws."""
        width = max(geom.width, 1)
        height = max(geom.height, 1)
        left = geom.margin_left / width
        bottom = geom.margin_bottom / height
        pos = [
            left,
            bottom,
            1.0 - geom.margin_right / width - left,
            1.0 - geom.margin_top / height - bottom,
        ]
        self.axes.set_position(pos)
        self.axes.set_xlim(window.jd_min, window.jd_max)
        # inverted y axis: mag_max at the bottom, mag_min (brighter) at the top
        self.axes.set_ylim(window.mag_max, window.mag_min)
        if ytick_format is not None:
            values = [window.mag_min + i / 4.0 * window.mag_span for i in range(5)]
            self.axes.set_yticks(values, labels=[ytick_format(v) for v in values])
        self.draw_idle()


class LightcurveCanvas(AnalysisPlotCanvas):
    """The mag-vs-JD scatter canvas: one color per session + legend, error
    bars, excluded points in red, the inverted mag axis (applied through
    :meth:`AnalysisPlotCanvas.apply_view`)."""

    def plot_points(
        self,
        points: tuple[LightcurvePoint, ...],
        sessions: tuple[str, ...],
        colors: dict[str, tuple[float, float, float, float]],
    ) -> None:
        """Redraw with the given points (frozen
        :class:`~...lightcurve.LightcurvePoint`\\ s): per-session series with
        error bars + legend, excluded points drawn in red on top."""
        ax = self.axes
        ax.clear()
        _style_axes(ax)
        ax.set_xlabel("JD", color=AXIS_COLOR, fontsize=9)
        ax.set_ylabel("mag (brighter at the top)", color=AXIS_COLOR, fontsize=9)
        if not points:
            ax.text(
                0.5,
                0.5,
                "no measurements yet",
                transform=ax.transAxes,
                ha="center",
                va="center",
                color=AXIS_COLOR,
                fontsize=9,
            )
            self.draw_idle()
            return
        for session_id in sessions:
            session_points = [p for p in points if p.session_id == session_id]
            if not session_points:
                continue
            color = colors.get(session_id, AXIS_COLOR)
            included = [p for p in session_points if not p.excluded]
            if included:
                self._errorbar(ax, included, color, label=session_id, zorder=2)
            excluded = [p for p in session_points if p.excluded]
            if excluded:
                self._errorbar(ax, excluded, EXCLUDED_COLOR, zorder=3)
        ax.legend(fontsize=8, facecolor=_PANEL_BG, labelcolor=AXIS_COLOR)
        self.draw_idle()

    @staticmethod
    def _errorbar(
        ax: Any,
        points: list[LightcurvePoint],
        color: tuple[float, float, float, float],
        *,
        label: str | None = None,
        zorder: int = 2,
    ) -> None:
        jds = [p.jd for p in points]
        mags = [p.mag for p in points]
        errs = [p.mag_err if p.mag_err is not None else 0.0 for p in points]
        has_err = any(p.mag_err is not None for p in points)
        ax.errorbar(
            jds,
            mags,
            yerr=errs if has_err else None,
            fmt="o",
            ms=4,
            color=color,
            ecolor=color,
            elinewidth=0.8,
            capsize=2,
            label=label,
            zorder=zorder,
        )


class LightcurveView(QWidget):
    """The lightcurve panel: mag-vs-JD plot (matplotlib canvas, one color per
    session, error bars, excluded marked, inverted mag axis, wheel
    zoom-at-cursor / drag pan / double-click reset via the pure transform
    math, click-a-point to toggle its outlier flag) side by side with the
    per-frame table — observing a
    :class:`~seestar_controller.analysis.lightcurve.LightcurveController`.

    Constructed with the shared lightcurve controller (the app passes it; a
    fresh standalone one is created when omitted, so the widget also works
    alone). ``invoke_on_main`` marshals worker-thread listener notifications
    onto the Qt main thread (default:
    :func:`seestar_controller.qt.viewer.invoke_on_main` — a zero-timer WITH
    the ``QApplication`` as context object).
    """

    def __init__(
        self,
        lightcurve_controller: LightcurveController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if lightcurve_controller is None:
            lightcurve_controller = LightcurveController(invoke_on_main=invoke_on_main)
        self._controller = lightcurve_controller
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._points: tuple[LightcurvePoint, ...] = ()
        self._sessions: tuple[str, ...] = ()
        self._colors: dict[str, tuple[float, float, float, float]] = {}
        self._point_ids: tuple[int, ...] = ()
        self._window: PlotWindow = full_window(())
        self._updating = False  # guard against programmatic signal loops

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)

        # header row: heading + Refresh + Reset zoom
        header = QHBoxLayout()
        heading = QLabel("Lightcurve")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        header.addStretch(1)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-read the project's lightcurve from the store"
        )
        self._refresh_button.clicked.connect(self._on_refresh_clicked)
        header.addWidget(self._refresh_button)
        self._reset_button = QPushButton("Reset zoom")
        self._reset_button.setToolTip(
            "Show the full lightcurve (double-click the plot does the same)"
        )
        self._reset_button.clicked.connect(lambda _c=False: self.reset_zoom())
        header.addWidget(self._reset_button)
        layout.addLayout(header)

        # plot | placeholder
        self._placeholder_label = QLabel("No measurements yet")
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder_label.setStyleSheet("color: #9a9996;")
        self._plot = LightcurveCanvas()
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        splitter.addWidget(self._build_table())
        splitter.addWidget(self._build_plot())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([320, 640])
        self._stack = QStackedWidget()
        self._stack.addWidget(self._placeholder_label)  # index 0
        self._stack.addWidget(splitter)  # index 1
        self._stack.setCurrentIndex(0)
        layout.addWidget(self._stack, stretch=1)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        # canvas events -> the pure zoom/pan/hit-test math
        self._plot.wheel_step.connect(self._on_wheel)
        self._plot.pan_delta.connect(self._on_pan)
        self._plot.picked.connect(self._on_picked)
        self._plot.resized.connect(self._on_canvas_resized)
        self._table.cellClicked.connect(self._on_cell_clicked)
        self._table.itemChanged.connect(self._on_item_changed)

        self._controller.add_listener(self._on_snapshot)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._render(self._controller.snapshot)

    # -- construction ------------------------------------------------------------

    def _build_table(self) -> QWidget:
        box = QWidget()
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(6, 6, 6, 6)
        box_layout.setSpacing(4)
        caption = QLabel("Measurements (click a row to flag/unflag an outlier)")
        caption.setStyleSheet("color: #9a9996; font-size: 11px;")
        box_layout.addWidget(caption)
        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["jd / utc", "mag", "± err", "excluded"])
        self._table.setMinimumWidth(260)
        self._table.setMinimumHeight(120)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.horizontalHeader().setSectionResizeMode(
            _COL_JD, QHeaderView.ResizeMode.Stretch
        )
        box_layout.addWidget(self._table, stretch=1)
        return box

    def _build_plot(self) -> QWidget:
        box = QWidget()
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(6, 6, 6, 6)
        box_layout.setSpacing(4)
        caption = QLabel("mag vs jd (brighter at the top)")
        caption.setStyleSheet("color: #9a9996; font-size: 11px;")
        box_layout.addWidget(caption)
        box_layout.addWidget(self._plot, stretch=1)
        return box

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> LightcurveController:
        """The pure-layer lightcurve controller backing this view."""
        return self._controller

    @property
    def lightcurve_controller(self) -> LightcurveController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def plot(self) -> LightcurveCanvas:
        """The mag-vs-JD canvas."""
        return self._plot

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
        """The status label (point/session counts / clean error)."""
        return self._status_label

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button (re-reads the store)."""
        return self._refresh_button

    @property
    def reset_button(self) -> QPushButton:
        """The Reset zoom button."""
        return self._reset_button

    @property
    def table(self) -> QTableWidget:
        """The per-frame measurements table."""
        return self._table

    def plot_points(self) -> tuple[LightcurvePoint, ...]:
        """The points currently plotted (frozen
        :class:`~...lightcurve.LightcurvePoint`\\ s)."""
        return self._points

    def session_colors(self) -> dict[str, tuple[float, float, float, float]]:
        """The current session -> RGBA color mapping (the legend colors)."""
        return dict(self._colors)

    @property
    def plot_window(self) -> PlotWindow:
        """The current view window (the zoom/pan state) — named
        ``plot_window`` because ``QWidget.window()`` already exists."""
        return self._window

    def measurement_rows(self) -> list[int]:
        """The current table rows (row indices; each carries the
        ``measurement_id`` in the first item's user role and the excluded
        checkbox in the last column)."""
        return list(range(self._table.rowCount()))

    def row_measurement_id(self, row: int) -> int | None:
        """The measurement id of table ``row`` (test helper)."""
        item = self._table.item(row, _COL_JD)
        return item.data(_ROLE_MEASUREMENT_ID) if item is not None else None

    def row_excluded(self, row: int) -> bool:
        """The excluded flag of table ``row`` (test helper)."""
        item = self._table.item(row, _COL_EXCLUDED)
        return item is not None and item.checkState() == Qt.CheckState.Checked

    def _geom(self) -> PlotGeometry:
        """The current plot geometry (the canvas size)."""
        return PlotGeometry(self._plot.width(), self._plot.height())

    def reset_zoom(self) -> PlotWindow:
        """Reset the view window to the full data range; returns it."""
        self._window = full_window(self._points)
        self._apply_view()
        return self._window

    def point_at(self, x: float, y: float) -> LightcurvePoint | None:
        """The data point within :data:`POINT_HIT_RADIUS_PX` of the widget
        pixel ``(x, y)`` (the closest one), or None — the hit-test of the
        click-to-toggle outlier gesture."""
        best = None
        best_dist = POINT_HIT_RADIUS_PX
        geom = self._geom()
        for point in self._points:
            px, py = data_to_screen(self._window, geom, point.jd, point.mag)
            dist = ((px - x) ** 2 + (py - y) ** 2) ** 0.5
            if dist <= best_dist:
                best_dist = dist
                best = point
        return best

    # -- events (the pure transform math) ---------------------------------------------

    def _on_refresh_clicked(self) -> None:
        """Refresh button: re-read the store (the controller notifies -> render)."""
        self._controller.refresh()

    def _apply_view(self) -> None:
        """Pin the axes to the current geometry and apply the current window."""
        self._plot.apply_view(self._window, self._geom())

    def _on_canvas_resized(self) -> None:
        self._apply_view()

    def _on_wheel(self, step: float, x: float, y: float) -> None:
        """Wheel = zoom around the cursor (scroll up, ``step > 0``, zooms
        in); the data point under the cursor stays fixed (pure math)."""
        if not self._points:
            return
        self._window = zoom_window_at(
            self._window, self._geom(), x, y, ZOOM_FACTOR**step
        )
        self._apply_view()

    def _on_pan(self, dx: float, dy: float) -> None:
        """Drag = pan: the content follows the cursor (pure math)."""
        if not self._points:
            return
        self._window = pan_window(self._window, self._geom(), dx, dy)
        self._apply_view()

    def _on_picked(self, x: float, y: float, dblclick: bool) -> None:
        """Single click on a data point toggles its outlier flag; a
        double-click resets the zoom to the full data range."""
        if dblclick:
            self.reset_zoom()
            return
        point = self.point_at(x, y)
        if point is None:
            return
        try:
            excluded = self._controller.toggle_excluded(point.measurement_id)
        except LightcurveError as exc:
            self._set_status(f"cannot flag the point: {exc}", error=True)
            return
        self._set_status(
            f"point {point.measurement_id} (jd {point.jd:.6f}) "
            + ("excluded as an outlier" if excluded else "included again")
            + " — it no longer feeds the periodogram",
            error=False,
        )

    # -- outlier flagging from the table ------------------------------------------------

    def _on_cell_clicked(self, row: int, _column: int) -> None:
        """Clicking a table row toggles the outlier exclusion of that point."""
        if self._updating:
            return
        measurement_id = self.row_measurement_id(row)
        if measurement_id is None:
            return
        self._toggle(measurement_id, None)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        """The excluded checkbox of a row was toggled directly."""
        if self._updating or item.column() != _COL_EXCLUDED:
            return
        measurement_id = self.row_measurement_id(item.row())
        if measurement_id is None:
            return
        self._toggle(measurement_id, item.checkState() == Qt.CheckState.Checked)

    def _toggle(self, measurement_id: int, excluded: bool | None) -> None:
        try:
            if excluded is None:
                now_excluded = self._controller.toggle_excluded(measurement_id)
            else:
                self._controller.set_excluded(measurement_id, excluded)
                now_excluded = excluded
        except LightcurveError as exc:
            self._set_status(f"cannot flag the point: {exc}", error=True)
            return
        self._set_status(
            f"point {measurement_id} "
            + ("excluded as an outlier" if now_excluded else "included again"),
            error=False,
        )
        # the store write emitted a new snapshot -> _render refreshed table+plot

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, render: Callable[[], None]) -> None:
        """Run ``render`` on the main thread — directly when already there,
        marshalled through ``self._invoke_on_main`` (a zero-timer WITH the
        ``QApplication`` as context object) when the listener was called from
        a worker thread. The callback is wrapped in a ``try/except
        RuntimeError`` guard at EVERY call site, so a queued callback that
        outlives the widget (destroyed meanwhile) cannot crash the main
        loop (the qa-smoke issue-06 lesson)."""

        def run() -> None:
            try:
                render()
            except RuntimeError:
                logger.debug("lightcurve view callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: LightcurveSnapshot) -> None:
        """Controller listener: render on the Qt main thread (notifications
        may come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy)."""
        self._controller.remove_listener(self._on_snapshot)

    def _render(self, snapshot: LightcurveSnapshot) -> None:
        """Render a frozen snapshot: update the points/colors, reset the view
        window when the data changed, switch plot/placeholder, rebuild the
        table, replot, and update the status."""
        ids = tuple(p.measurement_id for p in snapshot.points)
        if ids != self._point_ids:
            self._point_ids = ids
            self._window = full_window(snapshot.points)
        self._points = snapshot.points
        self._sessions = snapshot.sessions
        self._colors = {sid: session_color(snapshot.sessions, sid) for sid in snapshot.sessions}
        if self._controller.project is None:
            self._stack.setCurrentIndex(0)
            self._placeholder_label.setText(
                "No project open — open a project to see its lightcurve"
            )
        elif not snapshot.points:
            self._stack.setCurrentIndex(0)
            self._placeholder_label.setText(
                "No measurements yet — run photometry on a session first"
            )
        else:
            self._stack.setCurrentIndex(1)
        self._updating = True
        try:
            self._table.setRowCount(0)
            for point in snapshot.points:
                self._append_row(point)
        finally:
            self._updating = False
        self._plot.plot_points(snapshot.points, snapshot.sessions, self._colors)
        self._apply_view()
        if snapshot.error is not None:
            self._set_status(snapshot.error, error=True)
        else:
            self._set_status(
                f"{len(snapshot.points)} point(s) across "
                f"{len(snapshot.sessions)} session(s) — scroll to zoom, drag to pan, "
                "double-click to reset, click a point to toggle its outlier flag",
                error=False,
            )

    def _append_row(self, point: LightcurvePoint) -> None:
        """Append one table row: jd/utc, mag, mag_err, the excluded checkbox."""
        row = self._table.rowCount()
        self._table.insertRow(row)
        utc_time = point.utc[11:19] if len(point.utc) >= 19 else point.utc
        jd_item = QTableWidgetItem(f"{point.jd:.6f}  {utc_time}")
        jd_item.setData(_ROLE_MEASUREMENT_ID, point.measurement_id)
        self._table.setItem(row, _COL_JD, jd_item)
        self._table.setItem(row, _COL_MAG, QTableWidgetItem(f"{point.mag:.4f}"))
        err_text = f"±{point.mag_err:.4f}" if point.mag_err is not None else "—"
        self._table.setItem(row, _COL_ERR, QTableWidgetItem(err_text))
        check_item = QTableWidgetItem()
        check_item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        check_item.setCheckState(
            Qt.CheckState.Checked if point.excluded else Qt.CheckState.Unchecked
        )
        self._table.setItem(row, _COL_EXCLUDED, check_item)

    # -- status ------------------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


class LightcurvePage(QWidget):
    """The Lightcurve page: the ticket-06 export toolbar (Export CSV /
    Export folded CSV of the pure :mod:`seestar_controller.analysis.export`)
    on top, then the :class:`LightcurveView` (mag-vs-JD plot + per-frame
    table with outlier flagging) and the
    :class:`~seestar_controller.qt.period_view.PeriodView` (periodogram +
    folded lightcurve — pyside6-migration ticket 06).

    ``lightcurve_controller`` is the app's shared
    :class:`~seestar_controller.analysis.lightcurve.LightcurveController`
    (following the shared viewer controller's project — the currently open
    project) and ``period_controller`` the app's shared
    :class:`~seestar_controller.analysis.fold.PeriodController` bound to that
    same lightcurve controller (so both plots follow the open project), and
    ``quality_controller`` the app's shared
    :class:`~seestar_controller.frame_quality.trends.QualityController`
    (pyside6-migration ticket 07, also following the shared viewer
    controller's project); the app window passes all three via
    :func:`seestar_controller.qt.views.build_view`.
    When omitted, the page creates its own, so it also constructs standalone.
    ``invoke_on_main`` marshals worker-thread callbacks onto the Qt main
    thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`).
    """

    #: The pure-layer view id of this page.
    view_id = "lightcurve"

    def __init__(
        self,
        lightcurve_controller: LightcurveController | None = None,
        period_controller: Any | None = None,
        quality_controller: Any | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        # deferred import: qt.period_view imports this module's canvas base
        from .period_view import PeriodView
        from .quality_view import SessionQualityView

        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._lightcurve_controller = (
            lightcurve_controller
            if lightcurve_controller is not None
            else LightcurveController(invoke_on_main=self._invoke_on_main)
        )
        if period_controller is None:
            from seestar_controller.analysis.fold import PeriodController

            period_controller = PeriodController(
                self._lightcurve_controller, invoke_on_main=self._invoke_on_main
            )
        self._period_controller = period_controller
        # pyside6-migration ticket 07: the session-quality section (frame
        # quality) — the shared quality controller when passed, else a fresh
        # one following the lightcurve controller's viewer controller
        if quality_controller is None:
            from seestar_controller.frame_quality.trends import QualityController

            quality_controller = QualityController(
                viewer_controller=getattr(
                    self._lightcurve_controller, "viewer_controller", None
                ),
                invoke_on_main=self._invoke_on_main,
            )
        self._quality_controller = quality_controller

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # toolbar row: Export CSV + Export folded CSV + the export status
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(12, 6, 12, 0)
        toolbar.setSpacing(6)
        self._export_csv_button = QPushButton("Export CSV")
        self._export_csv_button.setToolTip(
            "Export the project's lightcurve as a CSV file"
        )
        self._export_csv_button.clicked.connect(self._on_export_csv_clicked)
        toolbar.addWidget(self._export_csv_button)
        self._export_folded_csv_button = QPushButton("Export folded CSV")
        self._export_folded_csv_button.setToolTip(
            "Export the phase-folded lightcurve (needs a selected period) as a CSV file"
        )
        self._export_folded_csv_button.clicked.connect(
            self._on_export_folded_csv_clicked
        )
        toolbar.addWidget(self._export_folded_csv_button)
        self._export_status = QLabel("")
        self._export_status.setStyleSheet("color: #9a9996;")
        toolbar.addWidget(self._export_status, stretch=1)
        layout.addLayout(toolbar)

        self._lightcurve_view = LightcurveView(
            self._lightcurve_controller, invoke_on_main=self._invoke_on_main
        )
        self._period_view = PeriodView(
            self._period_controller, invoke_on_main=self._invoke_on_main
        )
        # pyside6-migration ticket 07: the session-quality section of the
        # Lightcurve page (the GTK page carries it at the bottom too)
        self._quality_view = SessionQualityView(
            self._quality_controller, invoke_on_main=self._invoke_on_main
        )
        # qa-smoke issue 02: the page's natural height (~1900 px with the
        # quality section) is taller than a normal window, and a plain
        # QVBoxLayout gets squeezed instead (the trend plots clipped to
        # ~22 px visible at 1280x800). The three panels therefore live in a
        # vertical scroll area below the export toolbar, so the page
        # scrolls at short window heights instead of clipping.
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(self._lightcurve_view, stretch=1)
        content_layout.addWidget(self._period_view, stretch=1)
        content_layout.addWidget(self._quality_view)
        self._content_scroll = QScrollArea()
        self._content_scroll.setObjectName("lightcurveContentScroll")
        self._content_scroll.setWidgetResizable(True)
        self._content_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._content_scroll.setWidget(content)
        layout.addWidget(self._content_scroll, stretch=1)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def lightcurve_controller(self) -> LightcurveController:
        """The shared pure-layer lightcurve controller driving this page."""
        return self._lightcurve_controller

    @property
    def period_controller(self) -> Any:
        """The shared pure-layer period controller driving the period panel."""
        return self._period_controller

    @property
    def lightcurve_view(self) -> LightcurveView:
        """The lightcurve panel (plot + per-frame table)."""
        return self._lightcurve_view

    @property
    def content_scroll(self) -> QScrollArea:
        """The scroll area wrapping the page's panels (qa-smoke issue 02:
        the page is taller than a normal window, so it scrolls)."""
        return self._content_scroll

    @property
    def period_view(self) -> Any:
        """The period-analysis panel (periodogram + folded lightcurve)."""
        return self._period_view

    @property
    def quality_controller(self) -> Any:
        """The shared pure-layer quality controller (pyside6-migration
        ticket 07) driving the session-quality section of this page."""
        return self._quality_controller

    @property
    def quality_view(self) -> Any:
        """The session-quality section (summary card + per-frame table +
        FWHM / background / airmass trend plots, pyside6-migration ticket 07)."""
        return self._quality_view

    @property
    def export_csv_button(self) -> QPushButton:
        """The Export CSV button."""
        return self._export_csv_button

    @property
    def export_folded_csv_button(self) -> QPushButton:
        """The Export folded CSV button."""
        return self._export_folded_csv_button

    @property
    def export_status(self) -> QLabel:
        """The export status label."""
        return self._export_status

    # -- ticket 04: CSV export ------------------------------------------------------------

    def _set_export_status(self, message: str, *, error: bool) -> None:
        self._export_status.setText(message)
        self._export_status.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._export_status.setProperty("error", error)

    def _on_export_csv_clicked(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export lightcurve CSV", LIGHTCURVE_CSV_FILE
        )
        if path:
            self.export_lightcurve_to(path)

    def _on_export_folded_csv_clicked(self) -> None:
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export folded CSV", FOLDED_CSV_FILE
        )
        if path:
            self.export_folded_to(path)

    def _do_export(self, path: str, kind: str) -> None:
        """Run the pure export; ``kind`` is ``"lightcurve"`` or ``"folded"``.
        Errors surface as a red export status, never a crash."""
        project = self._lightcurve_controller.project
        if project is None:
            self._set_export_status("no project open — nothing to export", error=True)
            return
        try:
            if kind == "lightcurve":
                written = export_lightcurve_csv(project, path=path)
            elif kind == "folded":
                period = self._period_controller.period
                if period is None:
                    self._set_export_status(
                        "no period selected — compute the periodogram or set a period first",
                        error=True,
                    )
                    return
                jd0 = self._period_controller.snapshot.jd0
                written = export_folded_csv(project, period, path=path, jd0=jd0)
            else:
                raise ExportError(f"unknown export kind: {kind!r}")
        except (AnalysisError, OSError) as exc:
            self._set_export_status(f"export failed: {exc}", error=True)
            return
        self._set_export_status(f"exported {written}", error=False)

    def export_lightcurve_to(self, path: str) -> None:
        """Test/programmatic helper: export the lightcurve CSV to ``path``
        (same path as the Export CSV button, without the file dialog)."""
        self._do_export(path, "lightcurve")

    def export_folded_to(self, path: str) -> None:
        """Test/programmatic helper: export the folded CSV to ``path`` (same
        path as the Export folded CSV button, without the file dialog)."""
        self._do_export(path, "folded")


__all__ = [
    "AnalysisPlotCanvas",
    "LightcurveCanvas",
    "LightcurvePage",
    "LightcurveView",
    "invoke_on_main",
]
