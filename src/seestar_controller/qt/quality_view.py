"""The session-quality section — the PySide6 port of
:mod:`seestar_controller.frame_quality.quality_view` (pyside6-migration
ticket 07; the GTK original is the ``SessionQualityView`` /
``TrendPlot`` of that module, embedded at the bottom of the Lightcurve
view).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.frame_quality.trends` / `.metrics` / `.session`)
or eagerly by the package ``__init__`` — the pure layer stays toolkit-free
and headless-testable (see ``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- :class:`TrendPlot` — one trend plot (x = JD, y = the metric) as a
  matplotlib :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg`
  (Qt has no chart widget — the ticket-04/06 precedent in
  :mod:`seestar_controller.qt.results_view` / `.lightcurve_view`): axes +
  ticks + title, the points connected by a line, **flagged (rejected)
  points in red** (:data:`~seestar_controller.analysis.lightcurve.EXCLUDED_COLOR`),
  the series color from the analysis lightcurve view's
  :data:`~...lightcurve.SESSION_PALETTE`. The view window is the pure
  :class:`~seestar_controller.frame_quality.trends.TrendWindow` (reset to
  the full data range via the pure
  :func:`~seestar_controller.frame_quality.trends.full_trend_window` on
  every :meth:`TrendPlot.set_series`), and the empty state draws the
  placeholder text;
- :class:`SessionQualityView` — the session-quality section: a header row
  (heading, a **session selector** (:class:`QComboBox` fed from the
  controller's sessions) and a **Refresh** button), a **per-session summary
  card** (session, target, frames scored, rejected count + percent, median
  FWHM, median background), the **per-frame quality table**
  (:class:`QTableWidget` — one row per scored frame: jd/utc, FWHM, bg
  median/std, star count, the flagged marker), the **three trend plots**
  (FWHM vs time, background vs time, airmass vs time — the airmass plot
  shows a placeholder when the target coordinates are unknown), and a
  status label (counts / clean error).

:class:`SessionQualityView` is a thin observer over the UNCHANGED pure
:class:`~seestar_controller.frame_quality.trends.QualityController` (the
app owns one shared instance, following the shared viewer controller's
project; the window passes it down via
:func:`seestar_controller.qt.views.build_view`). Listener notifications
that arrive from a worker thread are marshalled onto the Qt main thread
through the injected ``invoke_on_main`` — a zero-timer WITH the
``QApplication`` as context object
(:func:`seestar_controller.qt.viewer.invoke_on_main`) — and every
marshalled callback is wrapped in a ``try/except RuntimeError`` guard so a
queued callback that outlives the widget (destroyed meanwhile) cannot crash
the main loop (the ticket-05/06 review lesson, applied from the start —
see :meth:`SessionQualityView._marshal`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.analysis.lightcurve import (
    AXIS_COLOR,
    EXCLUDED_COLOR,
    SESSION_PALETTE,
)
from seestar_controller.frame_quality.trends import (
    DEFAULT_TREND_WINDOW,
    QualityController,
    QualitySnapshot,
    TrendPoint,
    TrendWindow,
    full_trend_window,
)

from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructors take an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: Minimum canvas size (pixels) of a trend plot.
INITIAL_PLOT_WIDTH = 400
INITIAL_PLOT_HEIGHT = 150

#: The trend series color (the session palette's blue — the same palette the
#: lightcurve view uses for its first session).
SERIES_COLOR = SESSION_PALETTE[0]

#: Dark plot styling (matching the ticket-04 results panel).
_PANEL_BG = "#2b2b2b"

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}

#: Per-frame table columns.
_COL_JD = 0
_COL_FWHM = 1
_COL_BG_MEDIAN = 2
_COL_BG_STD = 3
_COL_STARS = 4
_COL_FLAGGED = 5

_TABLE_HEADERS = ["jd / utc", "fwhm (px)", "bg median", "bg std", "stars", "flagged"]


def _style_axes(ax: Any) -> None:
    """Apply the dark theme to a freshly cleared axes."""
    ax.set_facecolor(_PANEL_BG)
    ax.tick_params(colors=AXIS_COLOR, labelsize=8)
    for spine in ax.spines.values():
        spine.set_color(AXIS_COLOR)


class TrendPlot(FigureCanvasQTAgg):
    """One trend plot: x = JD, y = the metric — axes + ticks + title, the
    points connected by a line, flagged (rejected) points marked red.

    The view window is the pure
    :class:`~seestar_controller.frame_quality.trends.TrendWindow` (the y
    axis is NOT inverted: larger values are drawn higher), reset to the
    full data range by the pure
    :func:`~seestar_controller.frame_quality.trends.full_trend_window` on
    every :meth:`set_series` (exposed as :attr:`plot_window` — NOT
    ``window``, which would shadow :meth:`QWidget.window` and crash
    matplotlib's ``showEvent``; qa-smoke issue 01).
    """

    def __init__(
        self, title: str, y_label: str, parent: QWidget | None = None
    ) -> None:
        self.figure = Figure(figsize=(4.0, 1.8))
        super().__init__(self.figure)
        self.setParent(parent)
        self.setMinimumSize(INITIAL_PLOT_WIDTH, INITIAL_PLOT_HEIGHT)
        self.figure.patch.set_facecolor(_PANEL_BG)
        self.axes = self.figure.add_subplot(111)
        _style_axes(self.axes)
        self._title = title
        self._y_label = y_label
        self._points: tuple[TrendPoint, ...] = ()
        self._values: tuple[float | None, ...] = ()
        self._placeholder = "no data"
        self._window: TrendWindow = DEFAULT_TREND_WINDOW
        self._redraw()

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def title(self) -> str:
        """The plot's title (drawn above the plot)."""
        return self._title

    @property
    def y_label(self) -> str:
        """The y axis label."""
        return self._y_label

    def points(self) -> tuple[TrendPoint, ...]:
        """The trend points currently plotted."""
        return self._points

    def values(self) -> tuple[float | None, ...]:
        """The plotted y values (aligned with :meth:`points`; None = not drawn)."""
        return self._values

    @property
    def plot_window(self) -> TrendWindow:
        """The current view window — named ``plot_window`` because
        ``QWidget.window()`` already exists (the ticket-06 lightcurve-view
        convention; qa-smoke issue 01: a ``window`` property here shadows
        ``QWidget.window()``, matplotlib's ``showEvent`` calls
        ``self.window().windowHandle()``, and the resulting TypeError inside
        C++ event delivery segfaults shiboken on first show)."""
        return self._window

    @property
    def placeholder(self) -> str:
        """The empty-state text."""
        return self._placeholder

    def set_series(
        self,
        points: tuple[TrendPoint, ...],
        values: tuple[float | None, ...],
        *,
        placeholder: str | None = None,
    ) -> None:
        """Set the plotted series (``values`` aligned with ``points``; None
        values are not drawn) and reset the window to the full data range
        (the pure :func:`~...trends.full_trend_window`).
        ``placeholder`` overrides the empty-state text."""
        if len(values) != len(points):
            raise ValueError(
                f"values must align with points ({len(values)} != {len(points)})"
            )
        self._points = tuple(points)
        self._values = tuple(values)
        if placeholder is not None:
            self._placeholder = placeholder
        drawable = [v for v in self._values if v is not None]
        if self._points and drawable:
            self._window = full_trend_window(
                [p.jd for p in self._points], drawable  # type: ignore[arg-type]
            )
        else:
            self._window = DEFAULT_TREND_WINDOW
        self._redraw()

    # -- rendering ---------------------------------------------------------------

    def _redraw(self) -> None:
        """Redraw: title + axis labels, the window as the axis limits, the
        connecting line + one marker per point (flagged red), or the
        placeholder text when there is nothing drawable."""
        ax = self.axes
        ax.clear()
        _style_axes(ax)
        ax.set_title(self._title, color=AXIS_COLOR, fontsize=9)
        ax.set_xlabel("JD", color=AXIS_COLOR, fontsize=9)
        ax.set_ylabel(self._y_label, color=AXIS_COLOR, fontsize=9)
        window = self._window
        ax.set_xlim(window.x_min, window.x_max)
        ax.set_ylim(window.y_min, window.y_max)
        drawable = [
            (p, v) for p, v in zip(self._points, self._values) if v is not None
        ]
        if not drawable:
            ax.text(
                0.5,
                0.5,
                self._placeholder,
                transform=ax.transAxes,
                ha="center",
                va="center",
                color=AXIS_COLOR,
                fontsize=9,
            )
            self.draw_idle()
            return
        jds = [p.jd for p, _v in drawable]
        ys = [float(v) for _p, v in drawable]  # type: ignore[arg-type]
        ax.plot(jds, ys, color=SERIES_COLOR, alpha=0.6, linewidth=1.0, zorder=2)
        included = [(p.jd, float(v)) for p, v in drawable if not p.flagged]  # type: ignore[arg-type]
        flagged = [(p.jd, float(v)) for p, v in drawable if p.flagged]  # type: ignore[arg-type]
        if included:
            ax.scatter(
                [x for x, _y in included],
                [y for _x, y in included],
                s=16,
                color=SERIES_COLOR,
                zorder=3,
            )
        if flagged:
            ax.scatter(
                [x for x, _y in flagged],
                [y for _x, y in flagged],
                s=16,
                color=EXCLUDED_COLOR,
                zorder=4,
            )
        self.draw_idle()


class SessionQualityView(QWidget):
    """The session-quality section: session selector + Refresh on top, the
    per-session summary card, the per-frame quality table, and the three
    trend plots (FWHM / background / airmass vs time) — observing a
    :class:`~seestar_controller.frame_quality.trends.QualityController`.

    Constructed with the shared quality controller (the app passes it; a
    fresh standalone one is created when omitted, so the widget also works
    alone). ``invoke_on_main`` marshals worker-thread listener
    notifications onto the Qt main thread (default:
    :func:`seestar_controller.qt.viewer.invoke_on_main` — a zero-timer WITH
    the ``QApplication`` as context object).
    """

    def __init__(
        self,
        quality_controller: QualityController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if quality_controller is None:
            quality_controller = QualityController(invoke_on_main=invoke_on_main)
        self._controller = quality_controller
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._session_ids: list[str] = []
        self._updating = False  # guard against programmatic signal loops

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)

        # header row: heading + session selector + Refresh
        header = QHBoxLayout()
        heading = QLabel("Session quality")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        self._session_dropdown = QComboBox()
        self._session_dropdown.setToolTip(
            "The session whose quality trends are shown"
        )
        self._session_dropdown.setMinimumWidth(160)
        header.addWidget(self._session_dropdown, stretch=1)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-read the project's sessions and quality records from the store"
        )
        self._refresh_button.clicked.connect(self._on_refresh_clicked)
        header.addWidget(self._refresh_button)
        layout.addLayout(header)
        self._session_dropdown.currentIndexChanged.connect(
            self._on_session_selected
        )

        # the per-session summary card
        self._summary_card = QFrame()
        self._summary_card.setFrameShape(QFrame.Shape.StyledPanel)
        self._summary_card.setStyleSheet(
            "QFrame { background-color: #2b2b2b; border-radius: 6px; }"
        )
        grid = QGridLayout(self._summary_card)
        grid.setContentsMargins(12, 6, 12, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(2)
        self._session_value_label = self._summary_row(grid, 0, "Session")
        self._target_value_label = self._summary_row(grid, 1, "Target")
        self._frames_value_label = self._summary_row(grid, 2, "Frames scored")
        self._flagged_value_label = self._summary_row(grid, 3, "Rejected")
        self._fwhm_value_label = self._summary_row(grid, 4, "Median FWHM")
        self._background_value_label = self._summary_row(grid, 5, "Median background")
        layout.addWidget(self._summary_card)

        # the per-frame quality table
        table_box = QVBoxLayout()
        table_caption = QLabel("Per-frame quality (flagged = rejected outlier)")
        table_caption.setStyleSheet("color: #9a9996; font-size: 11px;")
        table_box.addWidget(table_caption)
        self._table = QTableWidget(0, len(_TABLE_HEADERS))
        self._table.setHorizontalHeaderLabels(_TABLE_HEADERS)
        self._table.setMinimumHeight(110)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table_box.addWidget(self._table, stretch=1)
        layout.addLayout(table_box)

        # the three trend plots
        self._fwhm_plot = TrendPlot("FWHM vs time (focus drift)", "FWHM (px)")
        self._background_plot = TrendPlot("Background vs time (sky quality)", "bg (ADU)")
        self._airmass_plot = TrendPlot("Airmass vs time", "airmass")
        for plot in (self._fwhm_plot, self._background_plot, self._airmass_plot):
            frame = QFrame()
            frame.setFrameShape(QFrame.Shape.StyledPanel)
            frame_layout = QVBoxLayout(frame)
            frame_layout.setContentsMargins(4, 4, 4, 4)
            frame_layout.addWidget(plot)
            layout.addWidget(frame)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        self._controller.add_listener(self._on_snapshot)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._render(self._controller.snapshot)

    @staticmethod
    def _summary_row(grid: QGridLayout, row: int, caption: str) -> QLabel:
        """One summary-card row: a dim caption + a value label; returns the
        value label."""
        caption_label = QLabel(caption)
        caption_label.setStyleSheet("color: #9a9996;")
        value_label = QLabel("—")
        grid.addWidget(caption_label, row, 0)
        grid.addWidget(value_label, row, 1)
        return value_label

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> QualityController:
        """The pure-layer quality controller backing this view."""
        return self._controller

    @property
    def quality_controller(self) -> QualityController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def session_dropdown(self) -> QComboBox:
        """The session selector."""
        return self._session_dropdown

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button (re-reads the store)."""
        return self._refresh_button

    @property
    def summary_card(self) -> QFrame:
        """The per-session summary card."""
        return self._summary_card

    @property
    def session_value_label(self) -> QLabel:
        """The summary card's session value."""
        return self._session_value_label

    @property
    def target_value_label(self) -> QLabel:
        """The summary card's target value."""
        return self._target_value_label

    @property
    def frames_value_label(self) -> QLabel:
        """The summary card's frames-scored value."""
        return self._frames_value_label

    @property
    def flagged_value_label(self) -> QLabel:
        """The summary card's rejected value (count + percent)."""
        return self._flagged_value_label

    @property
    def fwhm_value_label(self) -> QLabel:
        """The summary card's median-FWHM value."""
        return self._fwhm_value_label

    @property
    def background_value_label(self) -> QLabel:
        """The summary card's median-background value."""
        return self._background_value_label

    @property
    def table(self) -> QTableWidget:
        """The per-frame quality table."""
        return self._table

    @property
    def fwhm_plot(self) -> TrendPlot:
        """The FWHM-vs-time plot."""
        return self._fwhm_plot

    @property
    def background_plot(self) -> TrendPlot:
        """The background-vs-time plot."""
        return self._background_plot

    @property
    def airmass_plot(self) -> TrendPlot:
        """The airmass-vs-time plot."""
        return self._airmass_plot

    @property
    def status_label(self) -> QLabel:
        """The status label (counts / clean error)."""
        return self._status_label

    def selected_session_id(self) -> str | None:
        """The session id currently chosen in the dropdown (None when empty)."""
        index = self._session_dropdown.currentIndex()
        if 0 <= index < len(self._session_ids):
            return self._session_ids[index]
        return None

    def refresh_sessions(self) -> list[str]:
        """Re-list the project's sessions into the dropdown (keeps the current
        selection when still present). Returns the session ids."""
        sessions = list(self._controller.sessions())
        previous = self.selected_session_id()
        self._session_ids = [s for s in sessions]
        self._sync_dropdown(previous)
        return self._session_ids

    def _sync_dropdown(self, previous: str | None) -> None:
        """Rebuild the dropdown items from ``self._session_ids`` (signals
        blocked — the render path must not re-trigger a selection) and
        restore ``previous`` when still present, else index 0."""
        self._updating = True
        try:
            self._session_dropdown.blockSignals(True)
            self._session_dropdown.clear()
            self._session_dropdown.addItems(list(self._session_ids))
            if self._session_ids:
                if previous in self._session_ids:
                    index = self._session_ids.index(previous)
                else:
                    index = 0
                self._session_dropdown.setCurrentIndex(index)
        finally:
            self._session_dropdown.blockSignals(False)
            self._updating = False

    # -- events ------------------------------------------------------------------------

    def _on_refresh_clicked(self) -> None:
        """Refresh button: re-read the store (the controller notifies -> render)."""
        self._controller.refresh()

    def _on_session_selected(self, _index: int) -> None:
        """Dropdown selection changed -> select that session on the controller
        (which notifies -> render)."""
        if self._updating:
            return
        session_id = self.selected_session_id()
        if session_id is not None and session_id != self._controller.selected_session:
            self._controller.select_session(session_id)

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, render: Callable[[], None]) -> None:
        """Run ``render`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when the listener was
        called from a worker thread. The callback is wrapped in a
        ``try/except RuntimeError`` guard at EVERY call site, so a queued
        callback that outlives the widget (destroyed meanwhile) cannot crash
        the main loop (the ticket-05/06 review lesson)."""
        def run() -> None:
            try:
                render()
            except RuntimeError:
                logger.debug("quality view callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: QualitySnapshot) -> None:
        """Controller listener: render on the Qt main thread (notifications
        may come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy)."""
        self._controller.remove_listener(self._on_snapshot)

    def _render(self, snapshot: QualitySnapshot) -> None:
        """Render a frozen snapshot: update the dropdown (only when the
        session list changed, so the selection is not reset on every render),
        the summary card, the per-frame table, the three plots, and the status."""
        if tuple(snapshot.sessions) != tuple(self._session_ids):
            previous = self.selected_session_id()
            self._session_ids = list(snapshot.sessions)
            if self._session_ids:
                if previous in self._session_ids:
                    index = self._session_ids.index(previous)
                elif snapshot.session_id in self._session_ids:
                    index = self._session_ids.index(snapshot.session_id)
                else:
                    index = 0
                self._sync_dropdown(self._session_ids[index])
            else:
                self._sync_dropdown(None)
        trends = snapshot.trends
        if trends is None:
            self._session_value_label.setText(snapshot.session_id or "—")
            self._target_value_label.setText("—")
            self._frames_value_label.setText("0")
            self._flagged_value_label.setText("0 (0.0%)")
            self._fwhm_value_label.setText("—")
            self._background_value_label.setText("—")
            self._fwhm_plot.set_series((), ())
            self._background_plot.set_series((), ())
            self._airmass_plot.set_series(
                (), (), placeholder="target coordinates unknown — no airmass"
            )
            self._rebuild_table(())
        else:
            self._session_value_label.setText(trends.session_id)
            self._target_value_label.setText(trends.target or "—")
            self._frames_value_label.setText(str(trends.frame_count))
            self._flagged_value_label.setText(
                f"{trends.flagged_count} ({trends.rejected_percent:.1f}%)"
            )
            self._fwhm_value_label.setText(
                "—" if trends.median_fwhm is None else f"{trends.median_fwhm:.2f} px"
            )
            self._background_value_label.setText(
                "—"
                if trends.median_bg_median is None
                else f"{trends.median_bg_median:.1f} ADU"
            )
            self._fwhm_plot.set_series(trends.points, tuple(p.fwhm for p in trends.points))
            self._background_plot.set_series(
                trends.points, tuple(p.bg_median for p in trends.points)
            )
            if trends.has_airmass:
                self._airmass_plot.set_series(trends.points, trends.airmass)
            else:
                self._airmass_plot.set_series(
                    (), (), placeholder="target coordinates unknown — no airmass"
                )
            self._rebuild_table(trends.points)
        if snapshot.error is not None:
            self._set_status(snapshot.error, error=True)
        elif self._controller.project is None:
            self._set_status(
                "No project open — open a project to see its session quality",
                error=False,
            )
        elif trends is None:
            self._set_status(
                "No sessions yet — store some sub-frames first", error=False
            )
        else:
            self._set_status(
                f"{trends.frame_count} scored frame(s), {trends.flagged_count} rejected "
                f"({trends.rejected_percent:.1f}%) — red points are flagged outliers",
                error=False,
            )

    def _rebuild_table(self, points: tuple[TrendPoint, ...]) -> None:
        """Rebuild the per-frame quality table (one row per scored frame)."""
        self._updating = True
        try:
            self._table.setRowCount(0)
            for point in points:
                row = self._table.rowCount()
                self._table.insertRow(row)
                utc_time = point.utc[11:19] if len(point.utc) >= 19 else point.utc
                self._table.setItem(
                    row, _COL_JD, QTableWidgetItem(f"{point.jd:.6f}  {utc_time}")
                )
                fwhm_text = "—" if point.fwhm is None else f"{point.fwhm:.2f}"
                self._table.setItem(row, _COL_FWHM, QTableWidgetItem(fwhm_text))
                self._table.setItem(
                    row, _COL_BG_MEDIAN, QTableWidgetItem(f"{point.bg_median:.1f}")
                )
                self._table.setItem(
                    row, _COL_BG_STD, QTableWidgetItem(f"{point.bg_std:.2f}")
                )
                self._table.setItem(row, _COL_STARS, QTableWidgetItem(str(point.star_count)))
                flag_item = QTableWidgetItem()
                flag_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                )
                flag_item.setCheckState(
                    Qt.CheckState.Checked if point.flagged else Qt.CheckState.Unchecked
                )
                flag_item.setToolTip(", ".join(point.flag_reasons) if point.flag_reasons else "")
                self._table.setItem(row, _COL_FLAGGED, flag_item)
        finally:
            self._updating = False

    # -- status ------------------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "SessionQualityView",
    "TrendPlot",
    "invoke_on_main",
]
