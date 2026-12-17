"""The finding-chart panel — the PySide6 widget for ui-layout ticket 03 (the
Plan page's "field image around a resolved queue target").

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.observing.finding_chart` /
:mod:`.queue_controller`) or eagerly by the package ``__init__`` — the pure
layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterparts of the pure layers:

- :class:`FindingChartCanvas` — the chart plot: a
  :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` whose
  ``paintEvent`` blits the pure-rendered PNG
  (:func:`~seestar_controller.observing.finding_chart.render_finding_chart_png`,
  matplotlib Agg -> PNG bytes) CONTAIN-fitted and centered — the exact same
  pattern as the night-timeline :class:`~seestar_controller.qt.visibility_view.TimelineCanvas`;
- :class:`FindingChartView` — the Plan page's finding-chart section: a
  header row (heading, the **target combo** — one row per RESOLVED queue
  entry, :func:`~seestar_controller.observing.finding_chart.resolved_targets`
  — plus **Refresh** and **Export PNG**), the plot over a placeholder page
  (:class:`QStackedWidget`), and a status label.

The field stars come from the EXISTING resolve/catalog path — the pure
:func:`~seestar_controller.observing.finding_chart.build_finding_chart`
with the injectable ``star_lookup`` (default: the catalog facade's cached,
offline-graceful cone search,
:func:`~seestar_controller.observing.finding_chart.default_star_lookup`) —
no new catalog source, no network beyond what the catalog facade already
does. The build + render run on a daemon worker thread (the busy flag and
the render key are committed when the work starts, and a queue change
arriving mid-render re-renders on completion — the same pattern as the
timeline view), and the result lands on the Qt main thread through the
injected ``invoke_on_main`` (a zero-timer WITH the ``QApplication`` as
context object); every marshalled callback is wrapped in a
``try/except RuntimeError`` guard, so a queued callback that outlives the
widget cannot crash the main loop.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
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
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.observing.finding_chart import (
    DEFAULT_FIELD_RADIUS_DEG,
    DEFAULT_FOV_DEG,
    FindingChartError,
    FindingChartModel,
    StarLookup,
    build_finding_chart,
    entry_label,
    render_finding_chart_png,
    resolved_targets,
)

from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructors take an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: The render size of the finding chart (pixels) — the PNG is rendered at
#: exactly this size and scaled to the widget allocation when painted.
PLOT_WIDTH_PX = 560
PLOT_HEIGHT_PX = 560

#: Minimum canvas size (pixels) before the first real allocation.
INITIAL_PLOT_WIDTH = 320
INITIAL_PLOT_HEIGHT = 320

#: Default export file name.
EXPORT_PNG_NAME = "finding-chart.png"

#: Dark plot background (matching the other plot panels).
_PANEL_BG = "#2b2b2b"

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}

#: Placeholder texts.
PLACEHOLDER_EMPTY = (
    "No resolved targets in the queue — resolve a target (or add RA/Dec) "
    "to see its finding chart"
)
PLACEHOLDER_UNAVAILABLE = "Finding chart unavailable"


def qpixmap_from_png(png: bytes) -> QPixmap:
    """Build a :class:`QPixmap` from PNG bytes (``QPixmap.loadFromData`` —
    the Qt counterpart of the GTK PNG -> ``Gdk.Texture`` path)."""
    pixmap = QPixmap()
    pixmap.loadFromData(png, "PNG")
    return pixmap


class FindingChartCanvas(FigureCanvasQTAgg):
    """The finding-chart plot canvas: the pure-rendered PNG (matplotlib Agg ->
    :func:`~seestar_controller.observing.finding_chart.render_finding_chart_png`)
    blitted CONTAIN-fitted and centered on a
    :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` — the Qt
    counterpart of the GTK draw func (the same pattern as
    :class:`~seestar_controller.qt.visibility_view.TimelineCanvas`)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        self.figure = Figure(
            figsize=(PLOT_WIDTH_PX / 100.0, PLOT_HEIGHT_PX / 100.0), dpi=100
        )
        super().__init__(self.figure)
        self.setParent(parent)
        self.setMinimumSize(INITIAL_PLOT_WIDTH, INITIAL_PLOT_HEIGHT)
        self.figure.patch.set_facecolor(_PANEL_BG)
        self._pixmap: QPixmap | None = None

    def set_png(self, png: bytes) -> None:
        """Show the pure-rendered finding-chart PNG (scaled to the allocation
        on the next paint)."""
        pixmap = qpixmap_from_png(png)
        self._pixmap = pixmap if not pixmap.isNull() else None
        self.update()

    def clear(self) -> None:
        """Remove the plot image (the placeholder text is painted)."""
        self._pixmap = None
        self.update()

    def paintEvent(self, event: Any) -> None:
        """Blit the finding-chart PNG CONTAIN-fitted and centered (aspect
        preserved)."""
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
                self.rect(), Qt.AlignmentFlag.AlignCenter, "no finding chart rendered"
            )
        finally:
            painter.end()


@dataclass(frozen=True)
class _RenderOutcome:
    """The worker-thread render result (marshalled back to the main thread).

    ``kind`` is ``"ok"`` (model/png set), ``"empty"`` (no resolved queue
    target) or ``"error"`` (any failure — in ``status``)."""

    kind: str
    status: str = ""
    label: str = ""
    model: FindingChartModel | None = None
    png: bytes = b""


class FindingChartView(QWidget):
    """The Plan page's finding-chart section: target combo + plot + status.

    - ``queue_controller`` — the plan-queue controller (duck-typed:
      ``entries`` / ``add_listener`` / ``remove_listener``; the app's shared
      :class:`~seestar_controller.observing.queue_controller.PlanQueueController`).
      A fresh one is created when omitted, so the widget also works standalone;
    - ``star_lookup`` — the injectable field-star lookup
      ``(coord, radius_deg) -> stars`` (default:
      :func:`~seestar_controller.observing.finding_chart.default_star_lookup`,
      the catalog facade's cached cone search — the existing resolve/catalog
      path; tests inject a fake, so no test ever touches the network);
    - ``radius_deg`` / ``fov_deg`` — the chart's field radius / FOV rectangle
      side in degrees (see
      :func:`~seestar_controller.observing.finding_chart.build_finding_chart`);
    - ``invoke_on_main`` — marshals worker-thread completions onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        queue_controller: Any = None,
        *,
        star_lookup: StarLookup | None = None,
        radius_deg: float = DEFAULT_FIELD_RADIUS_DEG,
        fov_deg: float = DEFAULT_FOV_DEG,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if queue_controller is None:
            # lazy import: keep the widget's module import light (and free of
            # the observing dependency unless a standalone controller is needed)
            from seestar_controller.observing.queue_controller import (
                PlanQueueController,
            )

            queue_controller = PlanQueueController()
        self._queue_controller = queue_controller
        self._star_lookup = star_lookup
        self._radius_deg = radius_deg
        self._fov_deg = fov_deg
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._model: FindingChartModel | None = None
        self._png_bytes: bytes = b""
        self._busy = False
        self._render_seq = 0
        self._rerender = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # header row: heading + target combo + Refresh + Export PNG
        header = QHBoxLayout()
        heading = QLabel("Finding chart")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        header.addWidget(QLabel("Target"))
        self._target_combo = QComboBox()
        self._target_combo.setToolTip(
            "The resolved queue target the finding chart is rendered for "
            "(field image around its position, for pointing confirmation)"
        )
        self._target_combo.currentIndexChanged.connect(
            lambda _i: self._on_target_changed()
        )
        header.addWidget(self._target_combo, stretch=1)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-render the finding chart of the selected queue target "
            "(re-reads the queue + the catalog field stars)"
        )
        self._refresh_button.clicked.connect(lambda _c=False: self.refresh())
        header.addWidget(self._refresh_button)
        self._export_button = QPushButton("Export PNG")
        self._export_button.setToolTip("Save the finding chart as a PNG file")
        self._export_button.clicked.connect(self._on_export_clicked)
        header.addWidget(self._export_button)
        layout.addLayout(header)

        # plot | placeholder
        self._canvas = FindingChartCanvas()
        self._placeholder_label = QLabel(PLACEHOLDER_EMPTY)
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder_label.setStyleSheet("color: #9a9996;")
        self._placeholder_label.setWordWrap(True)
        placeholder_page = QWidget()
        self._placeholder_page = placeholder_page
        placeholder_layout = QVBoxLayout(placeholder_page)
        placeholder_layout.addStretch(1)
        placeholder_layout.addWidget(
            self._placeholder_label, alignment=Qt.AlignmentFlag.AlignCenter
        )
        placeholder_layout.addStretch(1)
        self._stack = QStackedWidget()
        self._stack.addWidget(placeholder_page)  # index 0
        self._stack.addWidget(self._canvas)  # index 1
        self._stack.setCurrentIndex(0)
        self._stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        layout.addWidget(self._stack, stretch=1)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        self._queue_controller.add_listener(self._on_queue_event)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self._rebuild_targets()
        self.refresh()

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def queue_controller(self) -> Any:
        """The plan-queue controller backing this view."""
        return self._queue_controller

    @property
    def star_lookup(self) -> StarLookup | None:
        """The injectable field-star lookup (None = the catalog facade's
        default cone search)."""
        return self._star_lookup

    @property
    def radius_deg(self) -> float:
        return self._radius_deg

    @property
    def fov_deg(self) -> float:
        return self._fov_deg

    @property
    def target_combo(self) -> QComboBox:
        """The resolved-target combo (one row per resolved queue entry)."""
        return self._target_combo

    @property
    def plot(self) -> FindingChartCanvas:
        """The finding-chart plot canvas."""
        return self._canvas

    @property
    def canvas(self) -> FindingChartCanvas:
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
        """The status label (summary line / clean error)."""
        return self._status_label

    @property
    def refresh_button(self) -> QPushButton:
        return self._refresh_button

    @property
    def export_button(self) -> QPushButton:
        return self._export_button

    @property
    def model(self) -> FindingChartModel | None:
        """The current finding-chart model (None when the last render failed
        or no target is resolved)."""
        return self._model

    @property
    def png_bytes(self) -> bytes:
        """The current rendered PNG bytes (empty before the first render)."""
        return self._png_bytes

    @property
    def busy(self) -> bool:
        """True while a finding-chart render runs on the worker thread
        (committed when the work starts, in :meth:`refresh`)."""
        return self._busy

    def current_target(self) -> tuple[int, Any] | None:
        """The currently selected resolved target as ``(queue index, entry)``
        (None when no target is resolved)."""
        index = self._target_combo.currentData()
        if index is None:
            return None
        entries = self._queue_controller.entries
        if not isinstance(index, int) or not 0 <= index < len(entries):
            return None
        entry = entries[index]
        if getattr(entry, "coord", None) is None:
            return None
        return (index, entry)

    def target_labels(self) -> tuple[str, ...]:
        """The combo row labels, in row order."""
        return tuple(
            self._target_combo.itemText(i) for i in range(self._target_combo.count())
        )

    def refresh(self) -> None:
        """Re-render the finding chart of the selected target on a daemon
        worker thread (re-reads the queue). The busy flag and the render key
        are committed HERE, when the work actually starts; a call while a
        render is in flight only marks a re-render, which the completion
        performs."""
        if self._busy:
            self._rerender = True
            return
        self._busy = True
        self._render_seq += 1
        seq = self._render_seq
        self._refresh_button.setEnabled(False)

        def work() -> None:
            outcome = self._compute()
            self._marshal(lambda: self._on_render_done(seq, outcome))

        threading.Thread(target=work, name="seestar-qt-finding-chart", daemon=True).start()

    def export_png(self, path: str | Path) -> Path:
        """Write the current finding-chart PNG to ``path``; returns the
        :class:`~pathlib.Path`. Raises :class:`FindingChartError` when
        nothing has been rendered yet."""
        if not self._png_bytes:
            raise FindingChartError(
                "nothing to export — the finding chart has not been rendered yet"
            )
        out = Path(path)
        out.write_bytes(self._png_bytes)
        return out

    # -- events ------------------------------------------------------------------------

    def _on_queue_event(self, event: Any) -> None:
        """Queue-changed listener: rebuild the target combo (keeping the
        selection when its entry is still there) and re-render (marshalled
        onto the main thread when the event comes from a worker thread)."""
        if threading.get_ident() == self._main_thread_id:
            self._rebuild_targets()
            self.refresh()
        else:
            def after_queue_event() -> None:
                self._rebuild_targets()
                self.refresh()

            self._marshal(after_queue_event)

    def _on_target_changed(self) -> None:
        """The combo selection changed: render the newly selected target."""
        self.refresh()

    def _on_export_clicked(self) -> None:
        """Export PNG button: a :class:`QFileDialog` save dialog; the chosen
        path is written via :meth:`export_png`."""
        model = self._model
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", model.label).strip("-") if model else ""
        initial = f"finding-chart-{slug or 'target'}.png"
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export finding chart PNG", initial, "PNG images (*.png)"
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

    def _compute(self) -> _RenderOutcome:
        """The pure render computation, run on the worker thread: pick the
        selected resolved target, build the model through the star lookup
        (the existing catalog path), render the PNG. Never raises — every
        failure becomes an outcome kind (shown inline, never a crash)."""
        target = self.current_target()
        if target is None:
            return _RenderOutcome("empty", "no resolved queue target")
        _index, entry = target
        label = entry_label(entry)
        try:
            model = build_finding_chart(
                label,
                entry.coord,
                radius_deg=self._radius_deg,
                fov_deg=self._fov_deg,
                star_lookup=self._star_lookup,
            )
            png = render_finding_chart_png(model)
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            return _RenderOutcome("error", f"{type(exc).__name__}: {exc}")
        return _RenderOutcome("ok", label=label, model=model, png=png)

    def _on_render_done(self, seq: int, outcome: _RenderOutcome) -> None:
        """Worker completion (on the main thread via ``invoke_on_main``):
        apply the outcome, then re-render when a queue change arrived while
        the render ran (the render key went stale)."""
        self._busy = False
        self._refresh_button.setEnabled(True)
        self._apply(outcome)
        if self._rerender or seq != self._render_seq:
            self._rerender = False
            self.refresh()

    # -- controller listener ---------------------------------------------------------------

    def _marshal(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the main thread — directly when already there,
        marshalled through the injected ``invoke_on_main`` (a zero-timer
        WITH the ``QApplication`` as context object) when called from a
        worker thread. The callback is wrapped in a ``try/except RuntimeError``
        guard at EVERY call site, so a queued callback that outlives the
        widget (destroyed meanwhile) cannot crash the main loop."""

        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("finding chart view callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the queue."""
        self._queue_controller.remove_listener(self._on_queue_event)

    # -- rendering ---------------------------------------------------------------------

    def _rebuild_targets(self) -> None:
        """Rebuild the target combo from the resolved queue entries, keeping
        the current selection when its queue index is still resolved."""
        previous = self._target_combo.currentData()
        self._target_combo.blockSignals(True)
        self._target_combo.clear()
        for index, entry in resolved_targets(self._queue_controller.entries):
            self._target_combo.addItem(entry_label(entry), index)
        if isinstance(previous, int) and any(
            self._target_combo.itemData(i) == previous
            for i in range(self._target_combo.count())
        ):
            row = next(
                i
                for i in range(self._target_combo.count())
                if self._target_combo.itemData(i) == previous
            )
            self._target_combo.setCurrentIndex(row)
        self._target_combo.blockSignals(False)

    def _apply(self, outcome: _RenderOutcome) -> None:
        """Apply a render outcome on the main thread: the plot or the
        placeholder, and the status line."""
        if outcome.kind == "ok":
            model = outcome.model
            assert model is not None
            self._model = model
            self._png_bytes = outcome.png
            self._canvas.set_png(outcome.png)
            self._stack.setCurrentWidget(self._canvas)
            self._set_status(
                f"{outcome.label} — {len(model.stars)} field star(s) within "
                f"{model.radius_deg:g}° · FOV {model.fov_deg:g}°",
                error=False,
            )
            return
        if outcome.kind == "empty":
            self._show_placeholder(PLACEHOLDER_EMPTY, outcome.status, error=False)
        else:
            self._show_placeholder(
                PLACEHOLDER_UNAVAILABLE, outcome.status, error=True
            )

    def _show_placeholder(
        self, placeholder_text: str, status_text: str, *, error: bool
    ) -> None:
        """Reset the render state and show the placeholder page + status."""
        self._model = None
        self._png_bytes = b""
        self._canvas.clear()
        self._stack.setCurrentWidget(self._placeholder_page)
        self._placeholder_label.setText(placeholder_text)
        self._set_status(status_text, error=error)

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


__all__ = [
    "EXPORT_PNG_NAME",
    "FindingChartCanvas",
    "FindingChartView",
    "qpixmap_from_png",
]
