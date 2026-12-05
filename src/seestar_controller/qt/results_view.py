"""The photometry results panel — the PySide6 port of
:mod:`seestar_controller.photometry.results_view` (pyside6-migration ticket
04).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.photometry.run` / :mod:`.picking` / :mod:`.measure`)
or eagerly by the package ``__init__`` — the pure layer stays toolkit-free and
headless-testable (see ``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- the **session chooser** is a :class:`QComboBox` (fed from
  :meth:`~seestar_controller.photometry.run.RunController.sessions`, carrying
  the session id in the item-data role) next to a **Refresh** and a **Run**
  :class:`QPushButton`, plus the issue-10 **Solve unsolved subs** button and
  the **WCS coverage** :class:`QLabel` in the same row; a **progress bar +
  label** :class:`QProgressBar` / :class:`QLabel` sits below, then the
  exclusion + skip labels;
- the **per-frame table** is a :class:`QTableWidget` (jd/utc, mag, mag_err,
  an "excluded" checkbox column — one row per lightcurve point; clicking a
  row or the checkbox toggles the outlier flag via
  :meth:`~seestar_controller.photometry.run.RunController.set_excluded`,
  which refreshes BOTH the table and the plot);
- the **scatter plot** of mag vs jd is a matplotlib
  :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` (Qt has no
  chart widget): the mag axis is inverted (brighter at the top), excluded
  points are drawn in red, and when the last run had a **check star** picked
  (check-star-plot tickets 01 + 02) the plot carries the check star's
  differential curve as a second series (amber, next to the target's blue)
  plus a **target − check** :class:`QCheckBox` toggle that adds the
  target-minus-check curve (purple) — the check curves come from the last
  :class:`~seestar_controller.photometry.run.RunReport`'s ``frame_results``,
  aligned to the lightcurve points by frame id, with a legend naming each
  series;
- the table and the plot sit side by side in a :class:`QSplitter` (the Qt
  counterpart of the GTK ``Gtk.Paned``).

:class:`ResultsPanel` is a thin observer over the pure
:class:`~seestar_controller.photometry.run.RunController`. The pure
:meth:`~seestar_controller.photometry.run.RunController.run_session` is
synchronous and toolkit-free, so the panel runs it on a daemon **worker
thread** and marshals the progress callback (and the listener notifications)
back onto the Qt main thread through ``invoke_on_main`` — a zero-timer WITH
the ``QApplication`` as context object
(:func:`seestar_controller.qt.viewer.invoke_on_main`, the same pattern as
:func:`seestar_controller.qt.app.invoke_on_main`) — the main loop NEVER
blocks on the FITS reads / photutils measuring. Issue 10: the **Solve
unsolved subs** button batch plate-solves the chosen session's unsolved
subs the same way (worker thread + progress + per-frame failures recorded
and skipped), then refreshes the WCS coverage label.

The panel re-renders on every frozen
:class:`~seestar_controller.photometry.run.RunSnapshot`.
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
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.astrometry import SessionSolveReport
from seestar_controller.photometry.run import RunController, RunError, RunSnapshot
from seestar_controller.store.frames import Frame

from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: Plot colors (hex): target points blue, the check-star series amber, the
#: target-minus-check series purple, excluded points red (check-star-plot
#: ticket 02).
POINT_COLOR = "#5c99f2"
CHECK_COLOR = "#fab833"
TMC_COLOR = "#bf73f2"
EXCLUDED_COLOR = "#e65c4d"
AXIS_COLOR = "#8c8c94"

#: One plotted point: ``(jd, mag, mag_err, excluded)``.
PlotPoint = tuple[float, float, float | None, bool]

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

_WCS_WARN_STYLE = "color: #e6a23c;"


class MagPlotCanvas(FigureCanvasQTAgg):
    """The mag-vs-jd scatter plot: a matplotlib canvas embedded in Qt.

    :meth:`plot_series` draws the series (one ``(label, color, points)`` per
    curve — target, plus the check-star series and, when enabled, the
    target-minus-check series), with error bars when ``mag_err`` is known,
    excluded points in red, the mag axis inverted (brighter at the top) and
    a legend naming each series.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        self.figure = Figure(figsize=(4.0, 3.0), tight_layout=True)
        super().__init__(self.figure)
        self.setParent(parent)
        self.setMinimumSize(260, 160)
        self._axes = self.figure.add_subplot(111)
        self._axes.set_facecolor("#2b2b2b")
        self.figure.patch.set_facecolor("#2b2b2b")
        self._axes.tick_params(colors=AXIS_COLOR, labelsize=8)
        for spine in self._axes.spines.values():
            spine.set_color(AXIS_COLOR)

    def plot_series(
        self,
        series: list[tuple[str, str, tuple[PlotPoint, ...]]],
    ) -> None:
        """Redraw the plot with the given series: ``(legend label, hex color,
        points)`` — each point ``(jd, mag, mag_err, excluded)``; excluded
        points are drawn in red on top of their series."""
        ax = self._axes
        ax.clear()
        ax.set_facecolor("#2b2b2b")
        ax.tick_params(colors=AXIS_COLOR, labelsize=8)
        for spine in ax.spines.values():
            spine.set_color(AXIS_COLOR)
        all_points = [p for _label, _color, points in series for p in points]
        if not all_points:
            ax.text(
                0.5,
                0.5,
                "no measurements yet — run a session",
                transform=ax.transAxes,
                ha="center",
                va="center",
                color=AXIS_COLOR,
                fontsize=9,
            )
            ax.set_xlabel("jd", color=AXIS_COLOR, fontsize=9)
            ax.set_ylabel("mag (brighter at the top)", color=AXIS_COLOR, fontsize=9)
            self.draw_idle()
            return
        for label, color, points in series:
            included = [p for p in points if not p[3]]
            excluded = [p for p in points if p[3]]
            for pts, point_color, zorder in (
                (included, color, 2),
                (excluded, EXCLUDED_COLOR, 3),
            ):
                if not pts:
                    continue
                jds = [p[0] for p in pts]
                mags = [p[1] for p in pts]
                errs = [p[2] if p[2] is not None else 0.0 for p in pts]
                has_err = any(p[2] is not None for p in pts)
                ax.errorbar(
                    jds,
                    mags,
                    yerr=errs if has_err else None,
                    fmt="o",
                    ms=4,
                    color=point_color,
                    ecolor=point_color,
                    elinewidth=0.8,
                    capsize=2,
                    label=label if pts is included else None,
                    zorder=zorder,
                )
        ax.invert_yaxis()  # brighter (smaller mag) at the top
        ax.set_xlabel("jd", color=AXIS_COLOR, fontsize=9)
        ax.set_ylabel("mag (brighter at the top)", color=AXIS_COLOR, fontsize=9)
        ax.legend(fontsize=8, facecolor="#2b2b2b", labelcolor=AXIS_COLOR)
        self.draw_idle()


class ResultsPanel(QWidget):
    """The photometry results panel: session chooser + Run button + progress
    + per-frame table + mag-vs-jd scatter plot (target series, plus the
    check-star series and the target-minus-check toggle when the last run had
    a check star — check-star-plot ticket 02), observing a
    :class:`~seestar_controller.photometry.run.RunController`.

    Constructed with the shared run controller (the app passes it; a fresh
    standalone one is created when omitted, so the widget also works alone).
    ``invoke_on_main`` marshals worker-thread progress / listener callbacks
    onto the Qt main thread (default:
    :func:`seestar_controller.qt.viewer.invoke_on_main` — a zero-timer WITH
    the ``QApplication`` as context object).
    """

    def __init__(
        self,
        run_controller: RunController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if run_controller is None:
            run_controller = RunController()
        self._controller = run_controller
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._run_thread: threading.Thread | None = None
        self._solve_thread: threading.Thread | None = None  # issue 10
        self._session_ids: list[str] = []
        self._updating = False  # guard against programmatic signal loops
        self._plot_points: tuple[PlotPoint, ...] = ()
        self._check_points: tuple[PlotPoint, ...] = ()
        self._tmc_points: tuple[PlotPoint, ...] = ()
        self._show_tmc = False  # the target-minus-check toggle state

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)

        heading = QLabel("Results")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        layout.addWidget(heading)

        run_row = QHBoxLayout()
        self._session_dropdown = QComboBox()
        self._session_dropdown.setToolTip(
            "The session whose sub-frames are measured"
        )
        self._session_dropdown.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        run_row.addWidget(self._session_dropdown, stretch=1)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-list the project's sessions and the stored lightcurve"
        )
        self._refresh_button.clicked.connect(self._on_refresh_clicked)
        run_row.addWidget(self._refresh_button)
        self._run_button = QPushButton("Run")
        self._run_button.setToolTip(
            "Measure all sub-frames of the chosen session (worker thread, "
            "progress shown below) and append the results to the lightcurve; "
            "flagged frames (frame quality) are excluded by default"
        )
        self._run_button.clicked.connect(self._on_run_clicked)
        run_row.addWidget(self._run_button)
        # issue 10: batch plate-solve the session's unsolved subs (no frame_wcs
        # row yet) so a re-Run can reproject the sky picks onto every frame
        self._solve_button = QPushButton("Solve unsolved subs")
        self._solve_button.setToolTip(
            "Plate-solve every sub-frame of the chosen session that has no "
            "stored WCS yet (worker thread, progress shown below; a frame "
            "that cannot be solved is skipped) — enables per-frame WCS "
            "reprojection on the next Run"
        )
        self._solve_button.clicked.connect(self._on_solve_clicked)
        run_row.addWidget(self._solve_button)
        # issue 10: the session's WCS coverage near the Run button
        # ("WCS: 4 of 512 subs solved")
        self._wcs_label = QLabel("")
        self._wcs_label.setStyleSheet("color: #9a9996; font-size: 11px;")
        run_row.addWidget(self._wcs_label)
        layout.addLayout(run_row)

        progress_row = QHBoxLayout()
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        progress_row.addWidget(self._progress_bar, stretch=1)
        self._progress_label = QLabel("")
        self._progress_label.setStyleSheet("color: #9a9996; font-size: 11px;")
        progress_row.addWidget(self._progress_label)
        layout.addLayout(progress_row)

        # frame-quality ticket 03: how many frames were excluded from the last
        # run and why (e.g. "2 frames excluded (fwhm×2)")
        self._exclusion_label = QLabel("")
        self._exclusion_label.setStyleSheet("color: #9a9996; font-size: 11px;")
        layout.addWidget(self._exclusion_label)

        # issue 09: the aggregated skip reasons of the last run (e.g. "479
        # frames skipped (non-positive-flux×479)") + the WCS-reprojection
        # coverage of the measured frames (e.g. "8 of 10 frames via per-frame
        # WCS reprojection (2 fixed-pixel)")
        self._skip_label = QLabel("")
        self._skip_label.setStyleSheet("color: #9a9996; font-size: 11px;")
        layout.addWidget(self._skip_label)

        # per-frame table + scatter plot side by side
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        splitter.addWidget(self._build_table())
        splitter.addWidget(self._build_plot())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([320, 640])
        layout.addWidget(splitter, stretch=1)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        self._controller.add_listener(self._on_snapshot)
        self.refresh_sessions()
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
        # qa-smoke issue 03: NO maximum height — the table has stretch=1 in
        # box_layout below, so it fills the pane's full height instead of
        # leaving a dead gap above it (the old setMaximumHeight(220) capped it)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        header = self._table.horizontalHeader()
        # qa-smoke issue 03: the "excluded" checkbox column must never be cut
        # off at a narrow (~320 px) pane — the numeric columns size to their
        # contents while "jd / utc" AND the last "excluded" column both
        # stretch, so together they always exactly fill the viewport (a plain
        # stretchLastSection does not shrink the last section back when the
        # pane is very narrow); the horizontal scrollbar is off, so the table
        # never needs an h-scroll at any pane width
        header.setSectionResizeMode(_COL_MAG, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_ERR, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(_COL_JD, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(_COL_EXCLUDED, QHeaderView.ResizeMode.Stretch)
        self._table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._table.cellClicked.connect(self._on_cell_clicked)
        self._table.itemChanged.connect(self._on_item_changed)
        box_layout.addWidget(self._table, stretch=1)
        return box

    def _build_plot(self) -> QWidget:
        box = QWidget()
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(6, 6, 6, 6)
        box_layout.setSpacing(4)
        plot_header = QHBoxLayout()
        caption = QLabel("mag vs jd (brighter at the top)")
        caption.setStyleSheet("color: #9a9996; font-size: 11px;")
        plot_header.addWidget(caption, stretch=1)
        # the target-minus-check toggle (check-star-plot ticket 02): adds the
        # target − check curve as a third series when a check star was picked
        self._tmc_toggle = QCheckBox("target − check")
        self._tmc_toggle.setToolTip(
            "Also plot the target-minus-check curve (needs a check star in "
            "the last run)"
        )
        self._tmc_toggle.toggled.connect(self._on_tmc_toggled)
        plot_header.addWidget(self._tmc_toggle)
        box_layout.addLayout(plot_header)
        self._plot = MagPlotCanvas()
        box_layout.addWidget(self._plot, stretch=1)
        return box

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> RunController:
        """The pure-layer run controller backing this panel."""
        return self._controller

    @property
    def run_controller(self) -> RunController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def run_button(self) -> QPushButton:
        """The Run button (starts the worker-thread run)."""
        return self._run_button

    @property
    def solve_button(self) -> QPushButton:
        """The Solve unsolved subs button (issue 10: starts the worker-thread
        batch plate-solve of the session's unsolved subs)."""
        return self._solve_button

    @property
    def wcs_label(self) -> QLabel:
        """The WCS coverage label (issue 10): ``"WCS: 4 of 512 subs solved"``
        for the chosen session — issue 16: with the low-confidence solves
        appended when there are any, ``"WCS: 512 of 512 subs solved
        (low-confidence: 512)"`` (plus the warning style); empty when no
        session is selected."""
        return self._wcs_label

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button (re-lists sessions + lightcurve)."""
        return self._refresh_button

    @property
    def session_dropdown(self) -> QComboBox:
        """The session chooser."""
        return self._session_dropdown

    @property
    def progress_bar(self) -> QProgressBar:
        """The progress bar shown while a run is in progress."""
        return self._progress_bar

    @property
    def progress_label(self) -> QLabel:
        """The progress label (``done/total — frame N`` while running)."""
        return self._progress_label

    @property
    def exclusion_label(self) -> QLabel:
        """The exclusion label (frame-quality ticket 03): after a run, how many
        sub-frames were excluded and why (``"2 frames excluded (fwhm×2)"``);
        empty before the first run."""
        return self._exclusion_label

    @property
    def skip_label(self) -> QLabel:
        """The skip label (issue 09): after a run, the aggregated skip reasons
        plus the WCS-reprojection coverage; empty before the first run."""
        return self._skip_label

    @property
    def table(self) -> QTableWidget:
        """The per-frame measurements table."""
        return self._table

    @property
    def plot(self) -> MagPlotCanvas:
        """The mag-vs-jd scatter plot canvas."""
        return self._plot

    @property
    def status_label(self) -> QLabel:
        """The status label (run summary / clean error)."""
        return self._status_label

    @property
    def tmc_toggle(self) -> QCheckBox:
        """The target-minus-check toggle checkbox."""
        return self._tmc_toggle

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

    def row_excluded_check(self, row: int) -> QTableWidgetItem | None:
        """The excluded checkbox item of table ``row`` (test helper)."""
        return self._table.item(row, _COL_EXCLUDED)

    def plot_points(self) -> tuple[PlotPoint, ...]:
        """The target series currently plotted: ``(jd, mag, mag_err, excluded)``."""
        return self._plot_points

    def check_plot_points(self) -> tuple[PlotPoint, ...]:
        """The check-star series currently plotted (empty when the last run had
        no check star): ``(jd, check_mag, check_mag_err, excluded)``."""
        return self._check_points

    def tmc_plot_points(self) -> tuple[PlotPoint, ...]:
        """The target-minus-check series currently plotted (empty when the last
        run had no check star): ``(jd, target_minus_check, err, excluded)``."""
        return self._tmc_points

    def show_target_minus_check(self) -> bool:
        """Whether the target-minus-check curve is currently shown."""
        return self._show_tmc

    def set_show_target_minus_check(self, show: bool) -> None:
        """Set the target-minus-check toggle (same as clicking it)."""
        self._tmc_toggle.setChecked(bool(show))

    def selected_session_id(self) -> str | None:
        """The session id currently chosen in the dropdown (None when empty)."""
        data = self._session_dropdown.currentData()
        return data if isinstance(data, str) else None

    def refresh_sessions(self) -> list:
        """Re-list the project's sessions into the dropdown (keeps the current
        selection when still present). Returns the sessions (empty on error,
        which is shown in the status label)."""
        try:
            sessions = self._controller.sessions()
        except RunError as exc:
            self.set_status(str(exc), error=True)
            # no project (anymore): clear the chooser so no stale ids remain
            self._session_ids = []
            self._session_dropdown.clear()
            return []
        previous = self.selected_session_id()
        try:
            counts = self._controller.session_sub_counts()
        except RunError:
            counts = {}
        self._session_ids = [s.id for s in sessions]
        # issue 20: mark zero-sub sessions as empty instead of hiding them
        self._updating = True
        try:
            self._session_dropdown.clear()
            for s in sessions:
                label = f"{s.started_at} — {s.id}"
                if counts.get(s.id, 0) == 0:
                    label += " (empty)"
                self._session_dropdown.addItem(label, s.id)
            if self._session_ids:
                index = (
                    self._session_ids.index(previous)
                    if previous in self._session_ids
                    else 0
                )
                self._session_dropdown.setCurrentIndex(index)
        finally:
            self._updating = False
        # qa-smoke issue 03: a successful re-list clears a stale error status
        # (e.g. the "no project" error shown before a project was opened —
        # the label would otherwise keep showing it even with a project open)
        if self._status_label.property("error"):
            self.set_status("", error=False)
        return sessions

    def run(self) -> threading.Thread | None:
        """Start the run of the selected session on a daemon worker thread
        (same as clicking Run); returns the thread, so callers (tests) can
        ``join()`` it. Re-entrant: a run already in progress is not restarted."""
        self._on_run_clicked()
        return self._run_thread

    def solve_unsolved_subs(self) -> threading.Thread | None:
        """Start the batch solve of the selected session's unsolved subs on a
        daemon worker thread (same as clicking Solve unsolved subs); returns
        the thread, so callers (tests) can ``join()`` it. Re-entrant: a solve
        (or run) already in progress is not restarted."""
        self._on_solve_clicked()
        return self._solve_thread

    def set_status(self, text: str, *, error: bool) -> None:
        """Set the status label (error styling when ``error``)."""
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)

    # -- run (worker thread + zero-timer marshalling) ------------------------------------

    def _on_run_clicked(self) -> None:
        if self._run_thread is not None and self._run_thread.is_alive():
            return
        session_id = self.selected_session_id()
        if session_id is None:
            self.set_status("no session to run — store some sub-frames first", error=True)
            return
        self.set_status(f"measuring session {session_id}…", error=False)
        self._run_button.setEnabled(False)

        def work() -> None:
            try:
                # synchronous + toolkit-free: safe on this worker thread; the store
                # writes are marshalled to the db-owning thread by the controller
                self._controller.run_session(session_id, on_progress=self._on_progress)
            except Exception as exc:  # surfaced as a clean status, never a crash  # noqa: BLE001
                self._marshal(
                    lambda exc=exc: self._on_run_failed(f"{type(exc).__name__}: {exc}")
                )

        self._run_thread = threading.Thread(
            target=work, name="photometry-run", daemon=True
        )
        self._run_thread.start()

    def _on_progress(self, done: int, total: int, frame: Frame) -> None:
        """The run's progress callback — called on the WORKER thread, so
        marshal the UI update onto the Qt main thread (through
        :meth:`_marshal` — a zero-timer WITH the ``QApplication`` as context
        object, guarded against a destroyed widget)."""
        self._marshal(lambda: self._render_progress(done, total, frame))

    def _render_progress(self, done: int, total: int, frame: Frame) -> None:
        fraction = (done / total) if total else 0.0
        self._progress_bar.setValue(round(100 * fraction))
        self._progress_label.setText(f"measuring {done}/{total} — frame {frame.id}")

    def _on_run_failed(self, message: str) -> None:
        self.set_status(message, error=True)
        self._run_button.setEnabled(True)

    # -- batch solve of the session's unsolved subs (issue 10) -------------------------------

    def _on_solve_clicked(self) -> None:
        if self._run_thread is not None and self._run_thread.is_alive():
            return  # a run is in progress — no concurrent solve
        if self._solve_thread is not None and self._solve_thread.is_alive():
            return
        session_id = self.selected_session_id()
        if session_id is None:
            self.set_status("no session to solve — store some sub-frames first", error=True)
            return
        self.set_status(f"solving unsolved subs of session {session_id}…", error=False)
        self._run_button.setEnabled(False)
        self._solve_button.setEnabled(False)

        def work() -> None:
            try:
                # synchronous + toolkit-free: safe on this worker thread; the store
                # reads/writes are marshalled to the db-owning thread by the
                # controller (_call_store), the solves stay on this thread
                report = self._controller.solve_session_unsolved(
                    session_id, on_progress=self._on_solve_progress
                )
            except Exception as exc:  # surfaced as a clean status, never a crash  # noqa: BLE001
                self._marshal(
                    lambda exc=exc: self._on_solve_failed(f"{type(exc).__name__}: {exc}")
                )
            else:
                self._marshal(
                    lambda report=report: self._on_solve_done(session_id, report)
                )

        self._solve_thread = threading.Thread(
            target=work, name="photometry-solve", daemon=True
        )
        self._solve_thread.start()

    def _on_solve_progress(self, done: int, total: int, frame: Frame) -> None:
        """The batch solve's progress callback — called on the WORKER thread,
        so marshal the UI update onto the Qt main thread (through
        :meth:`_marshal`, guarded against a destroyed widget)."""
        self._marshal(lambda: self._render_solve_progress(done, total, frame))

    def _render_solve_progress(self, done: int, total: int, frame: Frame) -> None:
        fraction = (done / total) if total else 0.0
        self._progress_bar.setValue(round(100 * fraction))
        self._progress_label.setText(f"solving {done}/{total} — frame {frame.id}")

    def _on_solve_done(self, session_id: str, report: SessionSolveReport) -> None:
        """The batch solve finished (on the Qt main thread): show the report
        summary, refresh the WCS coverage label, re-enable the buttons."""
        self._progress_bar.setValue(100 if report.attempted else 0)
        self._progress_label.setText(report.summary)
        self.set_status(f"session {session_id}: {report.summary}", error=False)
        self._refresh_wcs_label()
        self._run_button.setEnabled(True)
        self._solve_button.setEnabled(True)

    def _on_solve_failed(self, message: str) -> None:
        self.set_status(message, error=True)
        self._run_button.setEnabled(True)
        self._solve_button.setEnabled(True)

    def _refresh_wcs_label(self) -> None:
        """Re-read the WCS coverage of the chosen session and update the label
        (issue 10: ``"WCS: 508 of 512 subs solved"``); empty when no session is
        selected or the coverage cannot be read. Issue 16: when some solved
        subs are LOW-confidence, the label says so (``"WCS: 512 of 512 subs
        solved (low-confidence: 512)"``) and carries the warning style so the
        poor solve quality is visible at a glance."""
        session_id = self.selected_session_id()
        if session_id is None:
            self._wcs_label.setText("")
            self._wcs_label.setStyleSheet("color: #9a9996; font-size: 11px;")
            self._wcs_label.setProperty("warning", False)
            return
        try:
            coverage = self._controller.wcs_coverage(session_id)
        except RunError:
            self._wcs_label.setText("")
            self._wcs_label.setStyleSheet("color: #9a9996; font-size: 11px;")
            self._wcs_label.setProperty("warning", False)
            return
        self._wcs_label.setText(f"WCS: {coverage.summary}")
        if coverage.low_confidence:
            self._wcs_label.setStyleSheet(_WCS_WARN_STYLE)
            self._wcs_label.setProperty("warning", True)
        else:
            self._wcs_label.setStyleSheet("color: #9a9996; font-size: 11px;")
            self._wcs_label.setProperty("warning", False)

    def _on_refresh_clicked(self) -> None:
        self.refresh_sessions()
        self._render(self._controller.snapshot)

    # -- outlier flagging ----------------------------------------------------------------

    def _on_cell_clicked(self, row: int, _column: int) -> None:
        """Clicking a table row toggles the outlier exclusion of that point."""
        self._toggle_row(row)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        """The excluded checkbox of a row was toggled directly."""
        if self._updating or item.column() != _COL_EXCLUDED:
            return
        measurement_id = self.row_measurement_id(item.row())
        if measurement_id is None:
            return
        self._toggle_excluded(measurement_id, item.checkState() == Qt.CheckState.Checked)

    def _toggle_row(self, row: int) -> None:
        """Toggle the outlier flag of table ``row`` (same as clicking it)."""
        if self._updating:
            return
        measurement_id = self.row_measurement_id(row)
        if measurement_id is None:
            return
        self._toggle_excluded(measurement_id, not self.row_excluded(row))

    def _toggle_excluded(self, measurement_id: int, excluded: bool) -> None:
        try:
            self._controller.set_excluded(measurement_id, excluded)
        except RunError as exc:
            self.set_status(str(exc), error=True)
            return
        self.set_status(
            f"measurement {measurement_id} {'flagged as outlier' if excluded else 'included again'}",
            error=False,
        )
        # set_excluded() emitted a new snapshot -> _render refreshed table+plot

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
                logger.debug("results view callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: RunSnapshot) -> None:
        """Run-controller listener: render on the Qt main thread (the run goes
        on a worker thread, so marshal through ``self._invoke_on_main``; on
        the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _render(self, snapshot: RunSnapshot) -> None:
        """Render a frozen snapshot: re-list the session chooser when the
        controller's sessions differ from the listed ids (a project opened
        after this view was built — the same pattern as MoverOverlayView /
        QualityView), rebuild the table rows, replot, update the progress +
        status."""
        try:
            current_sessions = [s.id for s in self._controller.sessions()]
        except RunError:
            current_sessions = []  # no project (anymore)
        if current_sessions != self._session_ids:
            self.refresh_sessions()
        self._updating = True
        try:
            self._table.setRowCount(0)
            for m in snapshot.lightcurve:
                self._append_row(m)
        finally:
            self._updating = False
        self._plot_points = tuple(
            (m.jd, m.mag, m.mag_err, m.excluded) for m in snapshot.lightcurve
        )
        self._check_points, self._tmc_points = self._check_series(snapshot)
        self._redraw_plot()
        if snapshot.running and snapshot.progress is not None:
            p = snapshot.progress
            self._progress_bar.setValue(
                round(100 * (p.done / p.total)) if p.total else 0
            )
            self._progress_label.setText(
                f"measuring {p.done}/{p.total} — frame {p.frame_id}"
            )
        elif snapshot.report is not None:
            r = snapshot.report
            self._progress_bar.setValue(100)
            self._progress_label.setText(
                f"{len(r.measurements)} measured, {len(r.skipped)} skipped, "
                f"{r.excluded_count} excluded"
            )
        else:
            self._progress_bar.setValue(0)
            self._progress_label.setText("")
        # frame-quality ticket 03: the exclusion summary of the last run
        self._exclusion_label.setText(
            snapshot.report.exclusion_summary if snapshot.report is not None else ""
        )
        # issue 09: the aggregated skip reasons + WCS-reprojection coverage of
        # the last run (e.g. "479 frames skipped (non-positive-flux×479) — 33
        # of 512 frames via per-frame WCS reprojection (479 fixed-pixel)")
        if snapshot.report is not None:
            r = snapshot.report
            skip_text = r.skip_summary
            if r.measurements:
                skip_text = f"{skip_text} — {r.wcs_summary}"
            self._skip_label.setText(skip_text)
        else:
            self._skip_label.setText("")
        self._run_button.setEnabled(not snapshot.running)
        # issue 10: the solve button is disabled while a run or a solve batch
        # is in progress
        solve_running = self._solve_thread is not None and self._solve_thread.is_alive()
        self._solve_button.setEnabled(not snapshot.running and not solve_running)
        # issue 10: the WCS coverage of the chosen session near the Run button
        self._refresh_wcs_label()
        if snapshot.error is not None:
            self.set_status(snapshot.error, error=True)
        elif snapshot.report is not None:
            r = snapshot.report
            self.set_status(
                f"session {r.session_id}: {len(r.measurements)} measured, "
                f"{len(r.skipped)} skipped, {r.excluded_count} excluded — "
                f"{len(snapshot.lightcurve)} point(s) in the lightcurve",
                error=False,
            )

    def _check_series(
        self, snapshot: RunSnapshot
    ) -> tuple[tuple[PlotPoint, ...], tuple[PlotPoint, ...]]:
        """The check-star and target-minus-check series of the last run:
        ``(check_points, tmc_points)``, each ``(jd, mag, mag_err, excluded)``.

        The check curves live in the last :class:`RunReport`'s
        ``frame_results`` (the store keeps only the target's mag per
        measurement), zipped with the report's ``measurements`` (same order)
        and aligned to the lightcurve's excluded flags by frame id. Empty when
        no report yet or the run had no check star.
        """
        report = snapshot.report
        if report is None:
            return (), ()
        excluded_by_frame = {m.frame_id: m.excluded for m in snapshot.lightcurve}
        check_points: list[PlotPoint] = []
        tmc_points: list[PlotPoint] = []
        for measurement, fm in zip(report.measurements, report.frame_results):
            excluded = excluded_by_frame.get(measurement.frame_id, measurement.excluded)
            if fm.check_mag is not None and fm.check_mag_err is not None:
                check_points.append((fm.jd, fm.check_mag, fm.check_mag_err, excluded))
            if fm.target_minus_check is not None and fm.target_minus_check_err is not None:
                tmc_points.append(
                    (fm.jd, fm.target_minus_check, fm.target_minus_check_err, excluded)
                )
        return tuple(check_points), tuple(tmc_points)

    def _redraw_plot(self) -> None:
        """Redraw the scatter: the visible series are the target (blue), the
        check star (amber) when present, and the target-minus-check curve
        (purple) when the toggle is on."""
        series: list[tuple[str, str, tuple[PlotPoint, ...]]] = [
            ("target", POINT_COLOR, self._plot_points)
        ]
        if self._check_points:
            series.append(("check", CHECK_COLOR, self._check_points))
        if self._show_tmc and self._tmc_points:
            series.append(("target−check", TMC_COLOR, self._tmc_points))
        self._plot.plot_series(series)

    def _on_tmc_toggled(self, checked: bool) -> None:
        """The target-minus-check toggle: show/hide the third series."""
        self._show_tmc = bool(checked)
        self._redraw_plot()

    def _append_row(self, m: Any) -> None:
        """Append one table row: jd/utc, mag, mag_err, the excluded checkbox."""
        row = self._table.rowCount()
        self._table.insertRow(row)
        utc_time = m.utc[11:19] if len(m.utc) >= 19 else m.utc
        jd_item = QTableWidgetItem(f"{m.jd:.6f}  {utc_time}")
        jd_item.setData(_ROLE_MEASUREMENT_ID, m.id)
        self._table.setItem(row, _COL_JD, jd_item)
        self._table.setItem(row, _COL_MAG, QTableWidgetItem(f"{m.mag:.4f}"))
        err_text = f"±{m.mag_err:.4f}" if m.mag_err is not None else "—"
        self._table.setItem(row, _COL_ERR, QTableWidgetItem(err_text))
        check_item = QTableWidgetItem()
        check_item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        check_item.setCheckState(
            Qt.CheckState.Checked if m.excluded else Qt.CheckState.Unchecked
        )
        self._table.setItem(row, _COL_EXCLUDED, check_item)
