"""The variable-candidate view — the PySide6 port of
:mod:`seestar_controller.variable_scan.view` (pyside6-migration ticket 08).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.variable_scan.controller` / ``render`` /
``export``) or eagerly by the package ``__init__`` — the pure layer stays
toolkit-free and headless-testable (see ``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- :class:`VariableScanView` — the port of
  :class:`~seestar_controller.variable_scan.view.VariableScanView`:
  - a **header row** — heading, a **Refresh** button, a **Run scan** button
    (runs :func:`~seestar_controller.variable_scan.scan.scan_project` over
    all subs of all sessions on a worker thread), a **threshold slider**
    (:class:`QSlider` over an int range scaled by :data:`THRESHOLD_SCALE` —
    the same float-slider mapping the enhance editor uses — persisted via
    :func:`~seestar_controller.variable_scan.settings.set_scan_threshold`
    and re-filtering the list live), an **Export CSV** button
    (:class:`QFileDialog` save dialog — synchronous in Qt — then the export
    marshalled through the scan controller's ``invoke_on_main``) and an
    **Export GIF** button (the blink animation);
  - the **ranked candidate list** (:class:`QListWidget`) — one row per
    candidate with the rank, the Gaia source id, the **scatter ratio**
    (``variability`` = MAD / median error) and the frame count; activating a
    row selects the candidate on the controller;
  - the selected candidate's **lightcurve** — the ported analysis
    :class:`~seestar_controller.qt.lightcurve_view.LightcurveView` reused
    through a small duck-typed adapter (:class:`_CandidateLightcurveAdapter`)
    over the scan controller (the scan points mapped to analysis lightcurve
    points);
  - the selected candidate's **blink** — the star's cutout across all sub
    frames rendered by the UNCHANGED pure :mod:`.render` layer (PIL), shown
    on a :class:`~seestar_controller.qt.viewer.ImageCanvas` (PIL ->
    :func:`~seestar_controller.qt.viewer.qpixmap_from_pil`) over a
    placeholder page, with Prev / Blink / Next frame controls (the blink
    stepping via a repeating :class:`QTimer` — the Qt counterpart of the GTK
    ``GLib.timeout_add``; the animated GIF of the same cutouts is produced
    by :func:`~.render.render_blink_gif` and exportable via the Export GIF
    button);
  - a **status label** (candidate counts / clean error).

The view is a thin observer over the UNCHANGED pure
:class:`~seestar_controller.variable_scan.controller.ScanController` (the
app owns one shared instance, following the shared viewer controller's
project; the window passes it down via
:func:`seestar_controller.qt.views.build_view` to the Photometry page, which
embeds this widget as its "Variables" tab). It re-renders on every frozen
:class:`~seestar_controller.variable_scan.controller.ScanSnapshot`; listener
notifications that arrive from a worker thread are marshalled onto the Qt
main thread through the injected ``invoke_on_main`` — a zero-timer WITH the
``QApplication`` as context object
(:func:`seestar_controller.qt.viewer.invoke_on_main`) — and every marshalled
callback is wrapped in a ``try/except RuntimeError`` guard inside
:meth:`VariableScanView._marshal`, so a queued callback that outlives the
widget (destroyed meanwhile) cannot crash the main loop (the
ticket-05/06/07 review lesson).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.analysis.lightcurve import (
    LightcurveError,
    LightcurveSnapshot,
)
from seestar_controller.analysis.lightcurve import (
    LightcurvePoint as AnalysisLightcurvePoint,
)
from seestar_controller.variable_scan.controller import ScanController, ScanSnapshot
from seestar_controller.variable_scan.errors import ScanError
from seestar_controller.variable_scan.export import CANDIDATES_CSV_FILE

from .lightcurve_view import LightcurveView
from .viewer import ImageCanvas, invoke_on_main, qpixmap_from_pil

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: The blink step interval, in milliseconds.
BLINK_INTERVAL_MS = 500

#: Threshold slider range (the variability ratio cutoff).
THRESHOLD_MIN = 0.5
THRESHOLD_MAX = 10.0
THRESHOLD_STEP = 0.1

#: The threshold slider's int range is the value scaled by this factor (the
#: same float-slider mapping the enhance editor uses).
THRESHOLD_SCALE = 10

#: Item-data role carrying the candidate index on a list row.
_ROLE_CANDIDATE_INDEX = int(Qt.ItemDataRole.UserRole)

#: Threshold slider width request (pixels).
SLIDER_WIDTH = 140

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def _candidate_row_text(record: Any) -> str:
    """The one-line text of a candidate row (also used by the tests)."""
    source = "—" if record.source_id is None else str(record.source_id)
    return (
        f"#{record.rank} {source} ratio={record.variability:.2f} "
        f"frames={record.n_frames}"
    )


class _CandidateLightcurveAdapter:
    """The duck-typed lightcurve-controller adapter feeding the ported
    analysis :class:`~seestar_controller.qt.lightcurve_view.LightcurveView`
    with the selected scan candidate's points.

    The analysis widget needs ``add_listener`` / ``remove_listener`` /
    ``snapshot`` (a :class:`~seestar_controller.analysis.lightcurve.LightcurveSnapshot`)
    / ``project`` / ``refresh`` / ``toggle_excluded`` / ``set_excluded`` —
    this adapter provides them over the scan controller: :meth:`update` is
    called by the view on every scan snapshot and re-emits to the widget's
    listeners. Scan candidates have no persisted outlier flag, so
    ``toggle_excluded`` / ``set_excluded`` raise
    :class:`~seestar_controller.analysis.lightcurve.LightcurveError` (the
    widget catches it and shows a status).
    """

    def __init__(self, scan_controller: ScanController) -> None:
        self._scan = scan_controller
        self._listeners: list[Any] = []
        self._points: tuple[AnalysisLightcurvePoint, ...] = ()
        self._error: str | None = None

    @property
    def project(self) -> Any:
        """The scan controller's project (drives the widget's placeholder)."""
        return self._scan.project

    def add_listener(self, listener: Any) -> Any:
        if listener not in self._listeners:
            self._listeners.append(listener)
        return listener

    def remove_listener(self, listener: Any) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    @property
    def snapshot(self) -> LightcurveSnapshot:
        sessions = ("scan",) if self._points else ()
        return LightcurveSnapshot(points=self._points, sessions=sessions, error=self._error)

    def refresh(self) -> ScanSnapshot:
        return self._scan.refresh()

    def toggle_excluded(self, measurement_id: int) -> bool:
        raise LightcurveError(
            "scan candidates have no persisted outlier flag — "
            f"cannot toggle point {measurement_id!r}"
        )

    def set_excluded(self, measurement_id: int, excluded: bool) -> Any:
        raise LightcurveError(
            "scan candidates have no persisted outlier flag — "
            f"cannot set point {measurement_id!r} excluded={excluded!r}"
        )

    def update(self, snapshot: ScanSnapshot) -> None:
        """Push a scan snapshot: map the selected candidate's points to
        analysis lightcurve points and notify the widget's listeners."""
        self._points = tuple(
            AnalysisLightcurvePoint(
                measurement_id=i,
                jd=point.jd,
                utc="",
                mag=point.mag,
                mag_err=point.mag_err,
                session_id="scan",
                excluded=False,
            )
            for i, point in enumerate(snapshot.points)
        )
        self._error = snapshot.error
        frozen = self.snapshot
        for listener in list(self._listeners):
            listener(frozen)


class VariableScanView(QWidget):
    """The variable-candidate view: header (Refresh / Run scan / threshold
    slider / Export CSV / Export GIF), the ranked candidate list next to the
    selected candidate's lightcurve (the reused ported analysis
    LightcurveView) and blink (cutout canvas + Prev/Blink/Next), and a
    status label — observing a
    :class:`~seestar_controller.variable_scan.controller.ScanController`.

    - ``scan_controller`` — the pure-layer scan controller (the app's shared
      one, following the shared viewer controller's project); a fresh one is
      created when omitted, so the widget also works standalone;
    - ``invoke_on_main`` — marshals worker-thread completions onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        scan_controller: ScanController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = (
            scan_controller
            if scan_controller is not None
            else ScanController(invoke_on_main=invoke_on_main)
        )
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._row_texts: list[str] = []
        self._busy = False
        self._updating = False  # guard against programmatic signal loops
        self._lightcurve_adapter = _CandidateLightcurveAdapter(self._controller)
        # the blink timer: parented to this widget, so it lives (and fires)
        # on the Qt main thread and dies with the widget
        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(BLINK_INTERVAL_MS)
        self._blink_timer.timeout.connect(self._blink_tick)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(6)

        # header row: heading + Refresh + Run scan + threshold + exports
        header = QHBoxLayout()
        heading = QLabel("Variable scan")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-read the latest persisted scan run from the store"
        )
        self._refresh_button.clicked.connect(self._on_refresh_clicked)
        header.addWidget(self._refresh_button)
        self._run_button = QPushButton("Run scan")
        self._run_button.setToolTip(
            "Scan all sub-frames of all sessions for variable field stars "
            "(runs on a worker thread)"
        )
        self._run_button.clicked.connect(self._on_run_clicked)
        header.addWidget(self._run_button)
        threshold_caption = QLabel("Threshold")
        threshold_caption.setStyleSheet("color: #9a9996;")
        header.addWidget(threshold_caption)
        self._threshold_scale = QSlider(Qt.Orientation.Horizontal)
        self._threshold_scale.setToolTip(
            "Variability-ratio threshold: candidates with MAD / median error "
            "above this are listed (persisted in the project)"
        )
        self._threshold_scale.setRange(
            round(THRESHOLD_MIN * THRESHOLD_SCALE), round(THRESHOLD_MAX * THRESHOLD_SCALE)
        )
        self._threshold_scale.setSingleStep(max(1, round(THRESHOLD_STEP * THRESHOLD_SCALE)))
        self._threshold_scale.setPageStep(5)
        self._threshold_scale.setMinimumWidth(SLIDER_WIDTH)
        self._threshold_scale.valueChanged.connect(self._on_threshold_changed)
        header.addWidget(self._threshold_scale)
        self._threshold_label = QLabel("")
        self._threshold_label.setStyleSheet("color: #9a9996;")
        header.addWidget(self._threshold_label)
        self._export_csv_button = QPushButton("Export CSV")
        self._export_csv_button.setToolTip("Export the ranked candidate list as CSV")
        self._export_csv_button.clicked.connect(self._on_export_csv_clicked)
        header.addWidget(self._export_csv_button)
        self._export_gif_button = QPushButton("Export GIF")
        self._export_gif_button.setToolTip(
            "Export the selected candidate's blink as an animated GIF"
        )
        self._export_gif_button.clicked.connect(self._on_export_gif_clicked)
        header.addWidget(self._export_gif_button)
        layout.addLayout(header)

        # body: candidate list | lightcurve + blink
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._candidates_list = QListWidget()
        self._candidates_list.setFrameShape(QFrame.Shape.StyledPanel)
        self._candidates_list.setMinimumWidth(300)
        self._candidates_list.itemActivated.connect(self._on_row_activated)
        splitter.addWidget(self._candidates_list)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        # duck-typed adapter (documented on _CandidateLightcurveAdapter):
        self._lightcurve_widget = LightcurveView(
            self._lightcurve_adapter,  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
            invoke_on_main=self._invoke_on_main,
        )
        lc_frame = QFrame()
        lc_frame.setFrameShape(QFrame.Shape.StyledPanel)
        lc_frame_layout = QVBoxLayout(lc_frame)
        lc_frame_layout.setContentsMargins(4, 4, 4, 4)
        lc_frame_layout.addWidget(self._lightcurve_widget)
        right_layout.addWidget(lc_frame, stretch=1)

        # blink: cutout canvas | placeholder + frame controls
        blink_box = QWidget()
        blink_layout = QVBoxLayout(blink_box)
        blink_layout.setContentsMargins(0, 0, 0, 0)
        blink_layout.setSpacing(6)
        self._blink_canvas = ImageCanvas()
        self._blink_placeholder = QLabel(
            "No candidate selected — run a scan, then activate a candidate"
        )
        self._blink_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._blink_placeholder.setStyleSheet("color: #9a9996; font-size: 14px;")
        self._blink_stack = QStackedWidget()
        self._blink_stack.addWidget(self._blink_placeholder)  # index 0
        self._blink_stack.addWidget(self._blink_canvas)  # index 1
        self._blink_stack.setCurrentIndex(0)
        self._blink_stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        blink_layout.addWidget(self._blink_stack)
        controls = QHBoxLayout()
        self._prev_button = QPushButton("\u25c0 Prev")
        self._prev_button.setToolTip("Previous frame")
        self._prev_button.clicked.connect(lambda _c=False: self._step_prev())
        controls.addWidget(self._prev_button)
        self._blink_button = QToolButton()
        self._blink_button.setText("Blink")
        self._blink_button.setCheckable(True)
        self._blink_button.setToolTip("Step through the frames automatically")
        self._blink_button.toggled.connect(self._on_blink_toggled)
        controls.addWidget(self._blink_button)
        self._next_button = QPushButton("Next \u25b6")
        self._next_button.setToolTip("Next frame")
        self._next_button.clicked.connect(lambda _c=False: self._step_next())
        controls.addWidget(self._next_button)
        self._frame_label = QLabel("")
        self._frame_label.setStyleSheet("color: #9a9996;")
        controls.addWidget(self._frame_label, stretch=1)
        blink_layout.addLayout(controls)
        right_layout.addWidget(blink_box)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([340, 660])
        layout.addWidget(splitter, stretch=1)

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
    def controller(self) -> ScanController:
        """The pure-layer scan controller backing this view."""
        return self._controller

    @property
    def scan_controller(self) -> ScanController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def candidates_list(self) -> QListWidget:
        """The ranked candidate list (one row per candidate)."""
        return self._candidates_list

    @property
    def run_button(self) -> QPushButton:
        """The Run scan button."""
        return self._run_button

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button."""
        return self._refresh_button

    @property
    def threshold_scale(self) -> QSlider:
        """The threshold slider."""
        return self._threshold_scale

    @property
    def threshold_label(self) -> QLabel:
        """The label showing the current threshold value."""
        return self._threshold_label

    @property
    def export_csv_button(self) -> QPushButton:
        """The Export CSV button."""
        return self._export_csv_button

    @property
    def export_gif_button(self) -> QPushButton:
        """The Export GIF button."""
        return self._export_gif_button

    @property
    def lightcurve_widget(self) -> LightcurveView:
        """The reused analysis lightcurve widget of the selected candidate."""
        return self._lightcurve_widget

    @property
    def blink_canvas(self) -> ImageCanvas:
        """The blink cutout canvas."""
        return self._blink_canvas

    @property
    def blink_stack(self) -> QStackedWidget:
        """The blink canvas/placeholder stack."""
        return self._blink_stack

    @property
    def blink_placeholder(self) -> QLabel:
        """The blink placeholder page label."""
        return self._blink_placeholder

    @property
    def prev_button(self) -> QPushButton:
        return self._prev_button

    @property
    def next_button(self) -> QPushButton:
        return self._next_button

    @property
    def blink_button(self) -> QToolButton:
        return self._blink_button

    @property
    def blink_timer(self) -> QTimer:
        """The blink step timer."""
        return self._blink_timer

    @property
    def frame_label(self) -> QLabel:
        return self._frame_label

    @property
    def status_label(self) -> QLabel:
        """The status label (counts / clean error)."""
        return self._status_label

    @property
    def busy(self) -> bool:
        """True while a worker-thread operation is running."""
        return self._busy

    def candidate_row_texts(self) -> list[str]:
        """The one-line texts of the candidate rows, in list order."""
        return list(self._row_texts)

    def selected_candidate_index(self) -> int | None:
        """The index of the selected candidate row (None when none)."""
        item = self._candidates_list.currentItem()
        if item is None:
            return None
        return item.data(_ROLE_CANDIDATE_INDEX)

    # -- events ------------------------------------------------------------------------

    def _on_refresh_clicked(self) -> None:
        """Refresh button: re-read the store (the controller notifies -> render)."""
        try:
            self._controller.refresh()
        except ScanError as exc:
            self._set_status(str(exc), error=True)

    def _on_run_clicked(self) -> None:
        """Run scan button: run the scan on a worker thread (the controller
        notifies -> render; the store calls stay on the db thread)."""
        self._run_async(lambda: self._controller.run_scan())

    def _on_threshold_changed(self, value: int) -> None:
        """Threshold slider (``valueChanged`` — fires for user drags and
        programmatic ``setValue`` alike): persist + re-filter via the
        controller (the controller notifies -> render). Invalid values are
        rejected by the controller and shown as the status."""
        rounded = round(float(value) / THRESHOLD_SCALE, 1)
        self._threshold_label.setText(f"{rounded:.1f}")
        if rounded == self._controller.threshold:
            return
        try:
            self._controller.set_threshold(rounded)
        except ScanError as exc:
            self._set_status(f"invalid threshold: {exc}", error=True)

    def _on_row_activated(self, item: QListWidgetItem) -> None:
        """Candidate row activated -> select that candidate on the controller
        (which notifies -> render)."""
        index = item.data(_ROLE_CANDIDATE_INDEX)
        if index is None:
            return
        self._candidates_list.setCurrentRow(self._candidates_list.row(item))
        try:
            self._controller.select_candidate(index)
        except ScanError as exc:
            self._set_status(str(exc), error=True)

    def _on_export_csv_clicked(self) -> None:
        """Open a :class:`QFileDialog` save dialog for the candidates CSV
        (synchronous in Qt, so the chosen path is already on the main thread);
        the export itself goes through :meth:`_marshal` (the zero-timer
        marshalling onto the Qt main loop, guarded against a destroyed
        widget)."""
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Export candidates CSV",
            CANDIDATES_CSV_FILE,
            "CSV file (*.csv)",
        )
        if not path:
            return  # cancelled
        self._marshal(lambda: self._do_export(path, "csv"))

    def _on_export_gif_clicked(self) -> None:
        """Same as :meth:`_on_export_csv_clicked` for the blink GIF."""
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Export blink GIF",
            "blink.gif",
            "GIF image (*.gif)",
        )
        if not path:
            return  # cancelled
        self._marshal(lambda: self._do_export(path, "gif"))

    def _do_export(self, path: str, kind: str) -> None:
        """Run the export on the main loop; show the result in the status."""
        try:
            if kind == "csv":
                written = self._controller.export_csv(path)
                n = len(self._controller.snapshot.candidates)
                self._set_status(f"wrote {n} candidate(s) to {written}", error=False)
            else:
                gif = self._controller.snapshot.blink_gif
                if gif is None:
                    self._set_status(
                        "no blink GIF — run a scan and select a candidate first",
                        error=True,
                    )
                    return
                Path(path).write_bytes(gif)
                self._set_status(f"wrote blink GIF to {path}", error=False)
        except (ScanError, TypeError, OSError) as exc:
            self._set_status(f"export failed: {exc}", error=True)

    def _step_prev(self) -> None:
        """Prev button: display the previous blink frame (wraps)."""
        try:
            self._controller.prev_frame()
        except ScanError as exc:
            self._set_status(str(exc), error=True)

    def _step_next(self) -> None:
        """Next button: display the next blink frame (wraps)."""
        try:
            self._controller.next_frame()
        except ScanError as exc:
            self._set_status(str(exc), error=True)

    def _on_blink_toggled(self, checked: bool) -> None:
        """Blink toggle: start/stop the periodic frame stepping."""
        if checked:
            self._blink_timer.start()
        else:
            self._stop_blink()

    def _blink_tick(self) -> None:
        """One blink step: advance to the next frame (wraps)."""
        try:
            self._controller.next_frame()
        except ScanError as exc:
            self._set_status(str(exc), error=True)

    def _stop_blink(self) -> None:
        self._blink_timer.stop()

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop the blink timer and stop observing the controller
        (the GTK original removed its listener on destroy)."""
        self._stop_blink()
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
        self._set_buttons_sensitive(False)

        def work() -> None:
            try:
                fn()
            except Exception:  # never propagate to the thread
                logger.exception("variable scan worker failed")
            finally:
                self._marshal(self._on_work_done)

        threading.Thread(target=work, name="seestar-qt-scan", daemon=True).start()

    def _on_work_done(self) -> None:
        self._busy = False
        self._set_buttons_sensitive(True)

    def _set_buttons_sensitive(self, sensitive: bool) -> None:
        for button in (self._run_button, self._refresh_button):
            button.setEnabled(sensitive)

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
                logger.debug("variable scan callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: ScanSnapshot) -> None:
        """Controller listener: render on the Qt main thread (notifications
        may come from a worker thread, so marshal through the injected
        ``invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _render(self, snapshot: ScanSnapshot) -> None:
        """Render a frozen snapshot: the threshold slider, the candidate rows,
        the lightcurve (via the adapter), the blink canvas + frame label, and
        the status."""
        # threshold slider (signals blocked so setValue does not re-apply)
        self._updating = True
        try:
            self._threshold_scale.blockSignals(True)
            try:
                self._threshold_scale.setValue(
                    round((snapshot.threshold if snapshot.threshold else 3.0) * THRESHOLD_SCALE)
                )
            finally:
                self._threshold_scale.blockSignals(False)
        finally:
            self._updating = False
        self._threshold_label.setText(
            f"{snapshot.threshold:.1f}" if snapshot.threshold else ""
        )

        # candidate rows (rebuilt when the list changed)
        texts = [_candidate_row_text(r) for r in snapshot.candidates]
        if texts != self._row_texts:
            self._row_texts = texts
            self._candidates_list.clear()
            for index, record in enumerate(snapshot.candidates):
                item = QListWidgetItem(texts[index])
                item.setData(_ROLE_CANDIDATE_INDEX, index)
                item.setToolTip(
                    f"ra {record.ra_deg:.5f} dec {record.dec_deg:.5f} — "
                    f"MAD {record.mad:.4f}, median err {record.median_err:.4f}"
                )
                self._candidates_list.addItem(item)
            if (
                snapshot.selected_index is not None
                and 0 <= snapshot.selected_index < self._candidates_list.count()
            ):
                self._candidates_list.setCurrentRow(snapshot.selected_index)

        # lightcurve of the selected candidate (via the adapter)
        self._lightcurve_adapter.update(snapshot)

        # blink canvas
        if snapshot.blink_images and snapshot.frame_index is not None:
            index = min(snapshot.frame_index, len(snapshot.blink_images) - 1)
            try:
                self._blink_canvas.set_pixmap(qpixmap_from_pil(snapshot.blink_images[index]))
                self._blink_stack.setCurrentWidget(self._blink_canvas)
            except Exception:  # noqa: BLE001 - a bad image must never break the view
                self._blink_canvas.clear()
                self._blink_stack.setCurrentWidget(self._blink_placeholder)
        else:
            self._blink_canvas.clear()
            self._blink_stack.setCurrentWidget(self._blink_placeholder)

        # frame label
        n = len(snapshot.frames)
        if snapshot.frame_index is not None and n:
            frame = snapshot.frames[snapshot.frame_index]
            self._frame_label.setText(
                f"frame {snapshot.frame_index + 1}/{n} (id {frame.id}, {frame.utc})"
            )
        else:
            self._frame_label.setText("")

        # status
        if snapshot.error is not None:
            self._set_status(snapshot.error, error=True)
        else:
            self._set_status(snapshot.status or "", error=False)

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "BLINK_INTERVAL_MS",
    "THRESHOLD_MAX",
    "THRESHOLD_MIN",
    "THRESHOLD_SCALE",
    "THRESHOLD_STEP",
    "VariableScanView",
]
