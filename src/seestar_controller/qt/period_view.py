"""The period-analysis panel — the PySide6 port of
:mod:`seestar_controller.analysis.period_view` (pyside6-migration ticket
06).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.analysis.fold` / `.periodogram` / `.lightcurve`)
or eagerly by the package ``__init__`` — the pure layer stays toolkit-free
and headless-testable (see ``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- the **periodogram plot** (power vs period) and the **folded lightcurve
  plot** (mag vs phase 0–1) are matplotlib canvases
  (:class:`PeriodogramCanvas` / :class:`FoldedCanvas` over the shared
  :class:`~seestar_controller.qt.lightcurve_view.AnalysisPlotCanvas` base —
  Qt has no chart widget; the ticket-04 precedent is
  :mod:`seestar_controller.qt.results_view`). The axes rectangles are pinned
  to the pure
  :class:`~seestar_controller.analysis.lightcurve.PlotGeometry` margins, so
  the pure transforms map data to widget pixels exactly: the periodogram
  plots ``x = period`` / ``y = -power`` (window from the pure
  :func:`~seestar_controller.analysis.fold.periodogram_window`, y tick
  labels negated back to power), the folded plot ``x = phase`` (window from
  :func:`~seestar_controller.analysis.fold.folded_window`). Wheel zoom /
  drag pan / double-click reset go through the same pure
  :func:`~seestar_controller.analysis.lightcurve.zoom_window_at` /
  :func:`~seestar_controller.analysis.lightcurve.pan_window` math as the
  lightcurve view;
- the **top-N peaks** are drawn as amber markers and are **clickable**: a
  single click hit-tests them (within :data:`PEAK_HIT_RADIUS_PX` of a peak's
  screen position, via the pure
  :func:`~seestar_controller.analysis.lightcurve.data_to_screen`) and calls
  :meth:`~seestar_controller.analysis.fold.PeriodController.select_peak`,
  which selects AND persists the period;
- the **folded plot's points** are clickable too: a single click hit-tests
  them (within :data:`FOLDED_POINT_HIT_RADIUS_PX`,
  :meth:`PeriodView.folded_point_at`) and toggles the outlier flag via the
  bound lightcurve controller's
  :meth:`~seestar_controller.analysis.lightcurve.LightcurveController.toggle_excluded`
  (the store write refreshes the lightcurve, the period controller re-emits,
  and the point is redrawn marked red);
- the **header row** carries the heading, a **Compute periodogram** button
  (runs the Lomb-Scargle periodogram on a daemon worker thread; the result
  arrives as a controller snapshot marshalled onto the Qt main thread), and
  a **manual period entry** (a :class:`QDoubleSpinBox` in days + a **Set
  period** button, validated by the pure layer — an invalid value surfaces
  as a red status line, never a crash);
- the two plots sit side by side in a :class:`QSplitter` (the Qt
  counterpart of the GTK ``Gtk.Paned``).

:class:`PeriodView` is a thin observer over the pure
:class:`~seestar_controller.analysis.fold.PeriodController` (the app owns
one shared instance, bound to the shared lightcurve controller's project;
the window passes it down via
:func:`seestar_controller.qt.views.build_view`). Listener notifications that
arrive from a worker thread are marshalled onto the Qt main thread through
the injected ``invoke_on_main`` — a zero-timer WITH the ``QApplication`` as
context object (:func:`seestar_controller.qt.viewer.invoke_on_main`).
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
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.analysis.fold import (
    SOURCE_PEAK,
    FoldedPoint,
    FoldError,
    PeriodController,
    PeriodError,
    PeriodSnapshot,
    folded_window,
    periodogram_window,
)
from seestar_controller.analysis.lightcurve import (
    AXIS_COLOR,
    EXCLUDED_COLOR,
    ZOOM_FACTOR,
    LightcurveError,
    PlotGeometry,
    PlotWindow,
    data_to_screen,
    pan_window,
    session_color,
    zoom_window_at,
)
from seestar_controller.analysis.periodogram import Peak

from .lightcurve_view import (
    _PANEL_BG,
    INITIAL_PLOT_HEIGHT,
    INITIAL_PLOT_WIDTH,
    AnalysisPlotCanvas,
    _qt_invoke_on_main,
    _style_axes,
)
from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: Hit-test radius (pixels) around a peak marker for the click-to-select.
PEAK_HIT_RADIUS_PX = 10.0

#: Hit-test radius (pixels) around a folded data point for the
#: click-to-toggle outlier gesture.
FOLDED_POINT_HIT_RADIUS_PX = 6.0

#: The manual period entry range (days): the spin box bounds.
MANUAL_PERIOD_MIN_DAYS = 1e-9
MANUAL_PERIOD_MAX_DAYS = 1e6

#: The peak markers' color (RGBA, amber — the GTK original's highlight).
PEAK_COLOR: tuple[float, float, float, float] = (0.95, 0.62, 0.25, 1.0)

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def periodogram_window_of_empty() -> PlotWindow:
    """The placeholder periodogram window (no result yet): period 0.1–10 d,
    power 0–1 (negated)."""
    return PlotWindow(jd_min=0.1, jd_max=10.0, mag_min=-1.0, mag_max=0.0)


class PeriodogramCanvas(AnalysisPlotCanvas):
    """The periodogram canvas: the full spectrum as a line (``x = period``,
    ``y = -power`` so the largest power is at the top) plus the top-N peaks
    as amber markers (click hit-tested by the panel)."""

    def plot_result(
        self, result: Any, peaks: tuple[Peak, ...]
    ) -> None:
        """Redraw with the given frozen
        :class:`~seestar_controller.analysis.periodogram.PeriodogramResult`
        (None = placeholder text) and its peaks."""
        ax = self.axes
        ax.clear()
        _style_axes(ax)
        ax.set_xlabel("period [d]", color=AXIS_COLOR, fontsize=9)
        ax.set_ylabel("power", color=AXIS_COLOR, fontsize=9)
        if result is None:
            ax.text(
                0.5,
                0.5,
                "no periodogram yet — click Compute periodogram",
                transform=ax.transAxes,
                ha="center",
                va="center",
                color=AXIS_COLOR,
                fontsize=9,
            )
            self.draw_idle()
            return
        periods = [1.0 / float(f) for f in result.frequencies]
        powers = [-float(p) for p in result.powers]
        ax.plot(periods, powers, color=AXIS_COLOR, linewidth=1.0)
        for i, peak in enumerate(peaks):
            ax.scatter(
                [peak.period], [-peak.power], color=PEAK_COLOR, s=40, zorder=5
            )
            ax.annotate(
                f"#{i} {peak.period:.4g} d",
                (peak.period, -peak.power),
                textcoords="offset points",
                xytext=(7, -6),
                color=AXIS_COLOR,
                fontsize=8,
            )
        self.draw_idle()


class FoldedCanvas(AnalysisPlotCanvas):
    """The folded-lightcurve canvas: mag vs phase 0–1, one color per session
    + legend, error bars, excluded points red, the mag axis inverted."""

    def plot_folded(
        self,
        folded: tuple[FoldedPoint, ...],
        sessions: tuple[str, ...],
        colors: dict[str, tuple[float, float, float, float]],
    ) -> None:
        """Redraw with the given folded points (sorted by phase)."""
        ax = self.axes
        ax.clear()
        _style_axes(ax)
        ax.set_xlabel("phase", color=AXIS_COLOR, fontsize=9)
        ax.set_ylabel("mag (brighter at the top)", color=AXIS_COLOR, fontsize=9)
        if not folded:
            ax.text(
                0.5,
                0.5,
                "no period selected — click a peak or enter a period",
                transform=ax.transAxes,
                ha="center",
                va="center",
                color=AXIS_COLOR,
                fontsize=9,
            )
            self.draw_idle()
            return
        for session_id in sessions:
            session_points = [fp for fp in folded if fp.point.session_id == session_id]
            if not session_points:
                continue
            color = colors.get(session_id, AXIS_COLOR)
            included = [fp for fp in session_points if not fp.point.excluded]
            if included:
                self._errorbar(ax, included, color, label=session_id, zorder=2)
            excluded = [fp for fp in session_points if fp.point.excluded]
            if excluded:
                self._errorbar(ax, excluded, EXCLUDED_COLOR, zorder=3)
        ax.legend(fontsize=8, facecolor=_PANEL_BG, labelcolor=AXIS_COLOR)
        self.draw_idle()

    @staticmethod
    def _errorbar(
        ax: Any,
        folded: list[FoldedPoint],
        color: tuple[float, float, float, float],
        *,
        label: str | None = None,
        zorder: int = 2,
    ) -> None:
        phases = [fp.phase for fp in folded]
        mags = [fp.point.mag for fp in folded]
        errs = [fp.point.mag_err if fp.point.mag_err is not None else 0.0 for fp in folded]
        has_err = any(fp.point.mag_err is not None for fp in folded)
        ax.errorbar(
            phases,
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


class PeriodView(QWidget):
    """The period-analysis panel: periodogram plot (power vs period, top-N
    peaks clickable) + manual period entry + the phase-folded lightcurve
    (mag vs phase 0–1, one color per session, error bars, excluded marked,
    points clickable to toggle the outlier flag) — observing a
    :class:`~seestar_controller.analysis.fold.PeriodController`.

    Constructed with the shared period controller (the app passes it; a
    fresh standalone one is created when omitted, so the widget also works
    alone). ``invoke_on_main`` marshals worker-thread callbacks onto the Qt
    main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
    — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        period_controller: PeriodController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if period_controller is None:
            period_controller = PeriodController(invoke_on_main=invoke_on_main)
        self._controller = period_controller
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._compute_thread: threading.Thread | None = None
        self._result: Any = None  # the last PeriodogramResult
        self._peaks: tuple[Peak, ...] = ()
        self._folded: tuple[FoldedPoint, ...] = ()
        self._sessions: tuple[str, ...] = ()
        self._colors: dict[str, tuple[float, float, float, float]] = {}
        self._data_key: tuple = ()  # change detection for window resets
        self._periodogram_window: PlotWindow = periodogram_window_of_empty()
        self._folded_window: PlotWindow = folded_window(())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)

        # header row: heading + Compute periodogram + manual period entry
        header = QHBoxLayout()
        heading = QLabel("Period analysis")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        header.addStretch(1)
        self._compute_button = QPushButton("Compute periodogram")
        self._compute_button.setToolTip(
            "Run the Lomb-Scargle periodogram over the project's lightcurve "
            "(worker thread; the result lands on the main thread)"
        )
        self._compute_button.clicked.connect(self._on_compute_clicked)
        header.addWidget(self._compute_button)
        header.addWidget(QLabel("Period (days):"))
        self._period_spin = QDoubleSpinBox()
        self._period_spin.setRange(MANUAL_PERIOD_MIN_DAYS, MANUAL_PERIOD_MAX_DAYS)
        self._period_spin.setDecimals(6)
        self._period_spin.setSingleStep(0.01)
        self._period_spin.setValue(1.0)
        self._period_spin.setToolTip("Enter a known period in days")
        self._period_spin.editingFinished.connect(self._on_set_period)
        header.addWidget(self._period_spin)
        self._set_period_button = QPushButton("Set period")
        self._set_period_button.setToolTip(
            "Use the entered period (saved in the project)"
        )
        self._set_period_button.clicked.connect(self._on_set_period)
        header.addWidget(self._set_period_button)
        layout.addLayout(header)

        # the two plots side by side: periodogram | folded lightcurve
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_periodogram_plot())
        splitter.addWidget(self._build_folded_plot())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([480, 480])
        layout.addWidget(splitter, stretch=1)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        self._controller.add_listener(self._on_snapshot)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._render(self._controller.snapshot)

    # -- construction helpers ---------------------------------------------------------

    def _build_periodogram_plot(self) -> QWidget:
        """The periodogram plot box (caption + canvas)."""
        box = QWidget()
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(6, 6, 6, 6)
        box_layout.setSpacing(4)
        caption = QLabel("Periodogram (power vs period — click a peak)")
        caption.setStyleSheet("color: #9a9996; font-size: 11px;")
        box_layout.addWidget(caption)
        self._periodogram_plot = PeriodogramCanvas()
        self._periodogram_plot.setMinimumSize(INITIAL_PLOT_WIDTH, INITIAL_PLOT_HEIGHT)
        self._periodogram_plot.wheel_step.connect(
            lambda step, x, y: self._on_wheel(self._periodogram_plot, step, x, y)
        )
        self._periodogram_plot.pan_delta.connect(
            lambda dx, dy: self._on_pan(self._periodogram_plot, dx, dy)
        )
        self._periodogram_plot.picked.connect(self._on_periodogram_picked)
        self._periodogram_plot.resized.connect(
            lambda: self._apply_plot_view(self._periodogram_plot)
        )
        box_layout.addWidget(self._periodogram_plot, stretch=1)
        return box

    def _build_folded_plot(self) -> QWidget:
        """The folded lightcurve plot box (caption + canvas)."""
        box = QWidget()
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(6, 6, 6, 6)
        box_layout.setSpacing(4)
        caption = QLabel("Folded lightcurve (mag vs phase)")
        caption.setStyleSheet("color: #9a9996; font-size: 11px;")
        box_layout.addWidget(caption)
        self._folded_plot = FoldedCanvas()
        self._folded_plot.setMinimumSize(INITIAL_PLOT_WIDTH, INITIAL_PLOT_HEIGHT)
        self._folded_plot.wheel_step.connect(
            lambda step, x, y: self._on_wheel(self._folded_plot, step, x, y)
        )
        self._folded_plot.pan_delta.connect(
            lambda dx, dy: self._on_pan(self._folded_plot, dx, dy)
        )
        self._folded_plot.picked.connect(self._on_folded_picked)
        self._folded_plot.resized.connect(
            lambda: self._apply_plot_view(self._folded_plot)
        )
        box_layout.addWidget(self._folded_plot, stretch=1)
        return box

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> PeriodController:
        """The pure-layer period controller backing this view."""
        return self._controller

    @property
    def period_controller(self) -> PeriodController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def compute_button(self) -> QPushButton:
        """The Compute periodogram button."""
        return self._compute_button

    @property
    def period_spin(self) -> QDoubleSpinBox:
        """The manual period entry (days)."""
        return self._period_spin

    @property
    def set_period_button(self) -> QPushButton:
        """The Set period button (applies the manual entry)."""
        return self._set_period_button

    @property
    def periodogram_plot(self) -> PeriodogramCanvas:
        """The periodogram canvas."""
        return self._periodogram_plot

    @property
    def folded_plot(self) -> FoldedCanvas:
        """The folded lightcurve canvas."""
        return self._folded_plot

    @property
    def status_label(self) -> QLabel:
        """The status label (period/source/counts or a clean error)."""
        return self._status_label

    def peaks(self) -> tuple[Peak, ...]:
        """The currently plotted periodogram peaks."""
        return self._peaks

    def folded_points(self) -> tuple[FoldedPoint, ...]:
        """The currently plotted folded points (sorted by phase)."""
        return self._folded

    def session_colors(self) -> dict[str, tuple[float, float, float, float]]:
        """The current session -> RGBA color mapping (the folded plot legend)."""
        return dict(self._colors)

    @property
    def periodogram_window(self) -> PlotWindow:
        """The current periodogram view window (x = period, y = -power)."""
        return self._periodogram_window

    @property
    def folded_window(self) -> PlotWindow:
        """The current folded view window (x = phase, y = mag)."""
        return self._folded_window

    def peak_screen_positions(self) -> list[tuple[float, float]]:
        """The widget-pixel positions of the peak markers (for hit-testing/
        tests), via the pure transform."""
        geom = self._geom_for(self._periodogram_plot)
        return [
            data_to_screen(self._periodogram_window, geom, pk.period, -pk.power)
            for pk in self._peaks
        ]

    def reset_periodogram_zoom(self) -> PlotWindow:
        """Reset the periodogram window to the full spectrum; returns it."""
        self._periodogram_window = (
            periodogram_window(self._result)
            if self._result is not None
            else periodogram_window_of_empty()
        )
        self._apply_plot_view(self._periodogram_plot)
        return self._periodogram_window

    def reset_folded_zoom(self) -> PlotWindow:
        """Reset the folded window to the full phase 0–1 range; returns it."""
        self._folded_window = folded_window(self._folded)
        self._apply_plot_view(self._folded_plot)
        return self._folded_window

    def folded_point_at(self, x: float, y: float) -> FoldedPoint | None:
        """Hit-test the folded plot: the closest folded point whose widget
        pixel position is within :data:`FOLDED_POINT_HIT_RADIUS_PX` of
        ``(x, y)``, or ``None`` — the click-to-toggle outlier gesture."""
        if not self._folded:
            return None
        geom = self._geom_for(self._folded_plot)
        best = None
        best_dist = FOLDED_POINT_HIT_RADIUS_PX
        for fp in self._folded:
            px, py = data_to_screen(
                self._folded_window, geom, fp.phase, fp.point.mag
            )
            dist = ((px - x) ** 2 + (py - y) ** 2) ** 0.5
            if dist <= best_dist:
                best_dist = dist
                best = fp
        return best

    # -- per-plot window/geometry resolution --------------------------------------------

    def _window_for(self, plot: AnalysisPlotCanvas) -> PlotWindow:
        return (
            self._periodogram_window
            if plot is self._periodogram_plot
            else self._folded_window
        )

    def _set_window_for(self, plot: AnalysisPlotCanvas, window: PlotWindow) -> None:
        if plot is self._periodogram_plot:
            self._periodogram_window = window
        else:
            self._folded_window = window

    def _geom_for(self, plot: AnalysisPlotCanvas) -> PlotGeometry:
        return PlotGeometry(plot.width(), plot.height())

    def _apply_plot_view(self, plot: AnalysisPlotCanvas) -> None:
        """Pin ``plot``'s axes to its geometry and apply its window (the
        periodogram's y tick labels are negated back to power)."""
        if plot is self._periodogram_plot:
            plot.apply_view(
                self._periodogram_window,
                self._geom_for(plot),
                ytick_format=lambda v: f"{-v:.3g}",
            )
        else:
            plot.apply_view(self._folded_window, self._geom_for(plot))

    # -- events ------------------------------------------------------------------------

    def _on_compute_clicked(self) -> None:
        """Compute periodogram button: run it on a worker thread (it can take
        a moment); the result arrives as a snapshot on the main thread. A
        failure is carried by the snapshot's ``error`` (rendered below)."""
        if self._compute_thread is not None and self._compute_thread.is_alive():
            return
        self._set_status("computing periodogram…", error=False)
        self._compute_button.setEnabled(False)

        def work() -> None:
            try:
                self._controller.compute_periodogram()
            except PeriodError:
                pass  # the snapshot carries the error; rendered by the listener

        self._compute_thread = threading.Thread(
            target=work, name="periodogram-worker", daemon=True
        )
        self._compute_thread.start()

    def _on_set_period(self) -> None:
        """Set period button / entry finished: apply the manual entry through
        the pure controller (validated there); an invalid value surfaces as
        a red status line."""
        try:
            period = self._controller.set_manual_period(self._period_spin.value())
        except FoldError as exc:
            # FoldError (the superclass) covers both an invalid entry
            # (validate_period raises FoldError) and a persistence failure
            # (PeriodError, a FoldError subclass) — the red status path.
            self._set_status(f"invalid period: {exc}", error=True)
            return
        self._set_status(
            f"period set manually to {period:.6g} d (saved in the project)",
            error=False,
        )

    def _on_wheel(self, plot: AnalysisPlotCanvas, step: float, x: float, y: float) -> None:
        """Wheel = zoom around the cursor (scroll up zooms in; pure math)."""
        self._set_window_for(
            plot,
            zoom_window_at(
                self._window_for(plot), self._geom_for(plot), x, y, ZOOM_FACTOR**step
            ),
        )
        self._apply_plot_view(plot)

    def _on_pan(self, plot: AnalysisPlotCanvas, dx: float, dy: float) -> None:
        """Drag = pan: the content follows the cursor (pure math)."""
        self._set_window_for(
            plot, pan_window(self._window_for(plot), self._geom_for(plot), dx, dy)
        )
        self._apply_plot_view(plot)

    def _on_periodogram_picked(self, x: float, y: float, dblclick: bool) -> None:
        """Click on the periodogram plot: double-click resets the zoom; a
        single click hit-tests the peak markers (within
        :data:`PEAK_HIT_RADIUS_PX`) and selects the closest one — the pure
        controller persists it."""
        if dblclick:
            self.reset_periodogram_zoom()
            return
        if not self._peaks:
            return
        best_index = None
        best_dist = PEAK_HIT_RADIUS_PX
        for i, (px, py) in enumerate(self.peak_screen_positions()):
            dist = ((px - x) ** 2 + (py - y) ** 2) ** 0.5
            if dist <= best_dist:
                best_dist = dist
                best_index = i
        if best_index is None:
            return
        try:
            period = self._controller.select_peak(best_index)
        except PeriodError as exc:
            self._set_status(f"cannot select peak: {exc}", error=True)
            return
        self._set_status(
            f"selected peak #{best_index}: period {period:.6g} d (saved in the project)",
            error=False,
        )

    def _on_folded_picked(self, x: float, y: float, dblclick: bool) -> None:
        """Click on the folded plot: double-click resets the zoom; a single
        click hit-tests the folded points (within
        :data:`FOLDED_POINT_HIT_RADIUS_PX`) and toggles the outlier flag of
        the closest one through the shared lightcurve controller."""
        if dblclick:
            self.reset_folded_zoom()
            return
        fp = self.folded_point_at(x, y)
        if fp is None:
            return
        try:
            now_excluded = self._controller.lightcurve_controller.toggle_excluded(
                fp.point.measurement_id
            )
        except LightcurveError as exc:
            self._set_status(f"cannot toggle outlier flag: {exc}", error=True)
            return
        state = "excluded as an outlier" if now_excluded else "included again"
        self._set_status(f"point at phase {fp.phase:.4f} {state}", error=False)

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, render: Callable[[], None]) -> None:
        """Run ``render`` on the main thread — directly when already there,
        marshalled through ``self._invoke_on_main`` (a zero-timer WITH the
        ``QApplication`` as context object) when called from a worker
        thread. The callback is wrapped in a ``try/except RuntimeError``
        guard at EVERY call site, so a queued callback that outlives the
        widget (destroyed meanwhile) cannot crash the main loop (the
        qa-smoke issue-06 lesson)."""

        def run() -> None:
            try:
                render()
            except RuntimeError:
                logger.debug("period view callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: PeriodSnapshot) -> None:
        """Controller listener: render on the Qt main thread (notifications
        may come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy)."""
        self._controller.remove_listener(self._on_snapshot)

    def _render(self, snapshot: PeriodSnapshot) -> None:
        """Render a frozen snapshot: update the result/peaks/folded/colors,
        reset the view windows when the data changed, redraw both plots, and
        update the status."""
        lc_sessions = self._controller.lightcurve_controller.snapshot.sessions
        key = (
            id(snapshot.result),
            tuple(p.point.measurement_id for p in snapshot.folded),
            snapshot.period,
            lc_sessions,
        )
        if key != self._data_key:
            self._data_key = key
            if snapshot.result is not None:
                self._periodogram_window = periodogram_window(snapshot.result)
            self._folded_window = folded_window(snapshot.folded)
        self._result = snapshot.result
        self._peaks = snapshot.peaks
        self._folded = snapshot.folded
        self._sessions = lc_sessions
        self._colors = {sid: session_color(lc_sessions, sid) for sid in lc_sessions}
        # keep the manual entry in sync with the selected period (without
        # fighting the user while they edit)
        if (
            snapshot.period is not None
            and not self._period_spin.hasFocus()
            and abs(self._period_spin.value() - snapshot.period) > 1e-12
        ):
            self._period_spin.setValue(snapshot.period)
        self._periodogram_plot.plot_result(snapshot.result, snapshot.peaks)
        self._folded_plot.plot_folded(snapshot.folded, lc_sessions, self._colors)
        self._apply_plot_view(self._periodogram_plot)
        self._apply_plot_view(self._folded_plot)
        compute_running = (
            self._compute_thread is not None and self._compute_thread.is_alive()
        )
        self._compute_button.setEnabled(not compute_running)
        if snapshot.error is not None:
            self._set_status(snapshot.error, error=True)
        elif snapshot.period is not None:
            origin = (
                f"peak #{snapshot.peak_index}"
                if snapshot.source == SOURCE_PEAK
                else "manual"
            )
            fap = ""
            result = snapshot.result
            if result is not None and result.false_alarm_probability is not None:
                fap = f", FAP {result.false_alarm_probability:.2g}"
            self._set_status(
                f"period {snapshot.period:.6g} d ({origin}{fap}) — "
                f"{len(snapshot.folded)} point(s) folded across "
                f"{len(self._sessions)} session(s); click a peak or enter a period",
                error=False,
            )
        else:
            n_peaks = len(snapshot.peaks)
            self._set_status(
                f"no period selected — compute the periodogram ({n_peaks} peak(s) ready) "
                "or enter a period manually",
                error=False,
            )

    # -- status ------------------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "FOLDED_POINT_HIT_RADIUS_PX",
    "PEAK_HIT_RADIUS_PX",
    "FoldedCanvas",
    "PeriodView",
    "PeriodogramCanvas",
    "invoke_on_main",
    "periodogram_window_of_empty",
]
