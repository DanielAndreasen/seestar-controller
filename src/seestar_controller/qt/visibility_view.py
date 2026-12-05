"""The night-timeline view — the PySide6 port of
:mod:`seestar_controller.visibility.timeline_view` (pyside6-migration
ticket 10).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.visibility.planner` / :mod:`.timeline` /
:mod:`.render` / :mod:`.site`) or eagerly by the package ``__init__`` — the
pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- :class:`TimelineCanvas` — the timeline plot: a
  :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` whose
  ``paintEvent`` blits the pure-rendered PNG
  (:func:`~seestar_controller.visibility.render.render_timeline_png`,
  matplotlib Agg -> PNG bytes at the fixed render size) CONTAIN-fitted and
  centered — the Qt counterpart of the GTK ``DrawingArea`` draw func painting
  the cached cairo surface (the same pattern as ticket 09's
  :class:`~seestar_controller.qt.hr_diagram_view.HrDiagramCanvas`, minus the
  mouse events: the GTK timeline plot has none);
- :class:`VisibilityView` — the night-timeline view: a header row (heading,
  the night label, **Refresh**, **Export PNG** — a :class:`QFileDialog` save
  dialog; the programmatic :meth:`VisibilityView.export_png` drives the same
  write without the dialog), the plot over a placeholder page
  (:class:`QStackedWidget`), the **suggested order** list
  (:class:`QListWidget`, one row per queued entry in the suggested order, from
  :func:`~seestar_controller.visibility.timeline.suggested_labels`) with an
  **Apply suggested order** button (writes the reordered entries back through
  the queue controller's public :func:`~...timeline.apply_order` — a sequence
  of ``move`` calls, each notifying the queue's listeners), and a status
  label. The empty-state placeholder carries the actionable **Open Settings**
  button when the observing site is unset (visibility-planner issue 03) and
  an ``on_open_settings`` callback was given.

:class:`VisibilityView` is a thin observer over the UNCHANGED pure
:mod:`seestar_controller.visibility` timeline/render/site layers and the
observing plan-queue controller (duck-typed — the app passes its shared
:class:`~seestar_controller.observing.queue_controller.PlanQueueController`).
The render (astropy grid + matplotlib Agg) runs on a daemon worker thread —
the busy flag and the render key are committed when the work starts, and a
queue change arriving mid-render re-renders on completion — and the result
lands on the Qt main thread through the injected ``invoke_on_main`` (a
zero-timer WITH the ``QApplication`` as context object,
:func:`seestar_controller.qt.viewer.invoke_on_main`); every marshalled
callback is wrapped in a ``try/except RuntimeError`` guard inside
:meth:`VisibilityView._marshal`, so a queued callback that outlives the widget
(destroyed meanwhile) cannot crash the main loop (the ticket-05..09 review
lesson).
"""

from __future__ import annotations

import datetime
import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import astropy.units as u
import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.visibility.render import (
    DEFAULT_HEIGHT_PX,
    DEFAULT_WIDTH_PX,
    render_timeline_png,
)
from seestar_controller.visibility.site import (
    SITE_LATITUDE_KEY,
    SITE_LONGITUDE_KEY,
    Site,
    VisibilityError,
    default_location_entry,
)
from seestar_controller.visibility.timeline import (
    SettingsSource,
    TimelineModel,
    apply_order,
    build_timeline,
    format_local,
    resolve_settings,
    suggested_labels,
)

from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructors take an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: The render size of the timeline plot (pixels) — the PNG is rendered at
#: exactly this size and scaled to the widget allocation when painted (the
#: GTK original's convention).
PLOT_WIDTH_PX = DEFAULT_WIDTH_PX
PLOT_HEIGHT_PX = DEFAULT_HEIGHT_PX

#: Minimum canvas size (pixels) before the first real allocation.
INITIAL_PLOT_WIDTH = 480
INITIAL_PLOT_HEIGHT = 240

#: Default export file name.
EXPORT_PNG_NAME = "night-timeline.png"

#: Dark plot background (matching the ticket-04/06/09 plot panels).
_PANEL_BG = "#2b2b2b"

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def qpixmap_from_png(png: bytes) -> QPixmap:
    """Build a :class:`QPixmap` from PNG bytes (``QPixmap.loadFromData`` —
    the Qt counterpart of the GTK PNG -> ``Gdk.Texture`` path)."""
    pixmap = QPixmap()
    pixmap.loadFromData(png, "PNG")
    return pixmap


class TimelineCanvas(FigureCanvasQTAgg):
    """The timeline plot canvas: the pure-rendered PNG (matplotlib Agg ->
    :func:`~seestar_controller.visibility.render.render_timeline_png`)
    blitted CONTAIN-fitted and centered on a
    :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` — the Qt
    counterpart of the GTK ``DrawingArea`` draw func. No mouse events (the
    GTK original's plot has none)."""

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
        """Show the pure-rendered timeline PNG (scaled to the allocation on
        the next paint)."""
        pixmap = qpixmap_from_png(png)
        self._pixmap = pixmap if not pixmap.isNull() else None
        self.update()

    def clear(self) -> None:
        """Remove the plot image (the placeholder text is painted)."""
        self._pixmap = None
        self.update()

    def paintEvent(self, event: Any) -> None:
        """Blit the timeline PNG CONTAIN-fitted and centered (aspect
        preserved) — the Qt counterpart of the GTK draw func."""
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
                self.rect(), Qt.AlignmentFlag.AlignCenter, "no timeline rendered"
            )
        finally:
            painter.end()


@dataclass(frozen=True)
class _RenderOutcome:
    """The worker-thread render result (marshalled back to the main thread).

    ``kind`` is ``"ok"`` (model/night/png set), ``"empty"`` (the queue is
    empty), ``"unset"`` (the observing site is not set — the actionable
    placeholder) or ``"error"`` (any failure — in ``status``)."""

    kind: str
    status: str = ""
    model: TimelineModel | None = None
    night: datetime.date | None = None
    png: bytes = b""


class VisibilityView(QWidget):
    """The night-timeline view: plot + suggested queue order + apply/export.

    - ``queue_controller`` — the plan-queue controller (duck-typed: ``entries``
      / ``move`` / ``add_listener``; the app's shared
      :class:`~seestar_controller.observing.queue_controller.PlanQueueController`).
      A fresh one is created when omitted, so the widget also works standalone;
    - ``settings`` — the site settings source: a mapping (e.g.
      ``AppState.settings``) or a zero-arg callable returning one (the live
      settings of the app), read on every render via
      :func:`~seestar_controller.visibility.timeline.resolve_settings`.
      ``None`` means no site — the view shows the "set the observing site"
      placeholder;
    - ``night`` — the night date (a ``date``/``datetime``; ``None`` = tonight
      at the site's timezone, resolved on every render);
    - ``on_open_settings`` — an optional zero-arg callback invoked by the
      placeholder's **Open Settings** button when the observing site is unset
      (the app window passes its ``open_settings`` method, so the button opens
      the settings dialog where the Locations section lives);
    - ``invoke_on_main`` — marshals worker-thread completions onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        queue_controller: Any = None,
        *,
        settings: SettingsSource | None = None,
        night: Any = None,
        on_open_settings: Callable[[], None] | None = None,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if queue_controller is None:
            # lazy import: the observing package is pure, but keep the widget's
            # module import light (and free of the observing dependency unless
            # a standalone controller is actually needed)
            from seestar_controller.observing.queue_controller import (
                PlanQueueController,
            )

            queue_controller = PlanQueueController()
        self._queue_controller = queue_controller
        self._settings = settings
        self._night = night
        self._on_open_settings = on_open_settings
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._model: TimelineModel | None = None
        self._night_used: datetime.date | None = None
        self._png_bytes: bytes = b""
        # render state: the busy flag + the render key are committed when the
        # worker starts; a queue change arriving mid-render sets _rerender so
        # the completion re-renders instead of showing a stale plot
        self._busy = False
        self._render_seq = 0
        self._rerender = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # header row: heading + night label + Refresh + Export PNG
        header = QHBoxLayout()
        heading = QLabel("Night timeline")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        self._night_label = QLabel("")
        self._night_label.setStyleSheet("color: #9a9996;")
        header.addWidget(self._night_label)
        header.addStretch(1)
        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Recompute the timeline for tonight (or the set night)"
        )
        self._refresh_button.clicked.connect(lambda _c=False: self.refresh())
        header.addWidget(self._refresh_button)
        self._export_button = QPushButton("Export PNG")
        self._export_button.setToolTip("Save the timeline plot as a PNG file")
        self._export_button.clicked.connect(self._on_export_clicked)
        header.addWidget(self._export_button)
        layout.addLayout(header)

        # plot | placeholder
        self._canvas = TimelineCanvas()
        self._placeholder_label = QLabel(
            "The queue is empty — add targets above to see the night timeline"
        )
        self._placeholder_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder_label.setStyleSheet("color: #9a9996;")
        self._placeholder_label.setWordWrap(True)
        # visibility-planner issue 03: the placeholder page also carries the
        # "Open Settings" affordance, shown only in the unset-site state (and
        # only when an on_open_settings callback was given)
        self._open_settings_button = QPushButton("Open Settings")
        self._open_settings_button.setToolTip(
            "Open the settings dialog to enter the observing site"
        )
        self._open_settings_button.setVisible(False)
        self._open_settings_button.clicked.connect(
            lambda _c=False: self._on_open_settings_clicked()
        )
        placeholder_page = QWidget()
        self._placeholder_page = placeholder_page
        placeholder_layout = QVBoxLayout(placeholder_page)
        placeholder_layout.addStretch(1)
        placeholder_layout.addWidget(
            self._placeholder_label, alignment=Qt.AlignmentFlag.AlignCenter
        )
        placeholder_layout.addWidget(
            self._open_settings_button, alignment=Qt.AlignmentFlag.AlignCenter
        )
        placeholder_layout.addStretch(1)
        self._stack = QStackedWidget()
        self._stack.addWidget(self._placeholder_page)  # index 0
        self._stack.addWidget(self._canvas)  # index 1
        self._stack.setCurrentIndex(0)
        self._stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        layout.addWidget(self._stack, stretch=1)

        # suggested order list + Apply button
        group = QGroupBox("Suggested queue order")
        group_layout = QVBoxLayout(group)
        self._suggested_list = QListWidget()
        self._suggested_list.setMaximumHeight(140)
        group_layout.addWidget(self._suggested_list)
        self._apply_button = QPushButton("Apply suggested order")
        self._apply_button.setToolTip(
            "Reorder the plan queue into the suggested order (by best altitude window)"
        )
        self._apply_button.clicked.connect(lambda _c=False: self._on_apply_clicked())
        group_layout.addWidget(self._apply_button)
        layout.addWidget(group)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        self._queue_controller.add_listener(self._on_queue_event)
        # NB: connected through a lambda — a directly connected bound method
        # of the dying object is severed before `destroyed` is emitted
        self.destroyed.connect(lambda *_a: self._on_destroyed())
        self.refresh()

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def queue_controller(self) -> Any:
        """The plan-queue controller backing this view."""
        return self._queue_controller

    @property
    def controller(self) -> Any:
        """Alias of :attr:`queue_controller`."""
        return self._queue_controller

    @property
    def settings(self) -> SettingsSource | None:
        """The settings source (mapping or callable) the site is read from."""
        return self._settings

    @property
    def night(self) -> datetime.date | None:
        """The night date used by the last render (``None`` before the first
        successful render; the constructor's ``night`` when set)."""
        return self._night_used

    @property
    def plot(self) -> TimelineCanvas:
        """The timeline plot canvas."""
        return self._canvas

    @property
    def canvas(self) -> TimelineCanvas:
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
    def open_settings_button(self) -> QPushButton:
        """The placeholder's "Open Settings" button (visibility-planner issue
        03 — visible only in the unset-site state, and only when the view was
        constructed with an ``on_open_settings`` callback)."""
        return self._open_settings_button

    @property
    def on_open_settings(self) -> Callable[[], None] | None:
        """The callback the Open Settings button invokes (or ``None``)."""
        return self._on_open_settings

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
    def apply_button(self) -> QPushButton:
        """The 'Apply suggested order' button."""
        return self._apply_button

    @property
    def suggested_list(self) -> QListWidget:
        """The suggested-order list (one row per queued entry)."""
        return self._suggested_list

    @property
    def night_label(self) -> QLabel:
        """The header's night label."""
        return self._night_label

    @property
    def png_bytes(self) -> bytes:
        """The current rendered PNG bytes (empty before the first render)."""
        return self._png_bytes

    @property
    def model(self) -> TimelineModel | None:
        """The current timeline model (None when the last render failed)."""
        return self._model

    @property
    def busy(self) -> bool:
        """True while a timeline render runs on the worker thread (committed
        when the work starts, in :meth:`refresh`)."""
        return self._busy

    def suggested_order(self) -> tuple[int, ...]:
        """The currently suggested queue order (indices; empty when no model)."""
        return self._model.order if self._model is not None else ()

    def suggested_row_labels(self) -> tuple[str, ...]:
        """The labels of the suggested-order list rows, in row order."""
        return tuple(
            self._suggested_list.item(index).text()
            for index in range(self._suggested_list.count())
            if self._suggested_list.item(index) is not None
        )

    def refresh(self) -> None:
        """Recompute the timeline on a daemon worker thread (re-reads the
        settings + the queue). The busy flag and the render key are committed
        HERE, when the work actually starts; a call while a render is in
        flight only marks a re-render, which the completion performs."""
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

        threading.Thread(target=work, name="seestar-qt-timeline", daemon=True).start()

    def export_png(self, path: str | Path) -> Path:
        """Write the current timeline PNG to ``path``; returns the
        :class:`~pathlib.Path`. Raises :class:`VisibilityError` when nothing
        has been rendered yet."""
        if not self._png_bytes:
            raise VisibilityError(
                "nothing to export — the timeline has not been rendered yet"
            )
        out = Path(path)
        out.write_bytes(self._png_bytes)
        return out

    # -- events ------------------------------------------------------------------------

    def _on_queue_event(self, event: Any) -> None:
        """Queue-changed listener: re-render (marshalled onto the main thread
        through the injected ``invoke_on_main`` when the event comes from a
        worker thread)."""
        if threading.get_ident() == self._main_thread_id:
            self.refresh()
        else:
            self._marshal(self.refresh)

    def _on_apply_clicked(self) -> None:
        """Apply button: write the suggested order back to the plan queue via
        the queue controller's public ``move`` API (the queue events
        re-render the view)."""
        model = self._model
        if model is None:
            self._set_status("no timeline to apply — render first", error=True)
            return
        try:
            moves = apply_order(self._queue_controller, model.order)
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        if moves == 0:
            self._set_status("queue already in the suggested order", error=False)
        else:
            self._set_status(
                f"applied suggested order ({moves} move{'s' if moves != 1 else ''})",
                error=False,
            )

    def _on_export_clicked(self) -> None:
        """Export PNG button: a :class:`QFileDialog` save dialog; the chosen
        path is written via :meth:`export_png`."""
        night = self._night_used
        initial = f"night-timeline-{night.isoformat() if night else 'tonight'}.png"
        path, _filter = QFileDialog.getSaveFileName(
            self, "Export timeline PNG", initial, "PNG images (*.png)"
        )
        if not path:
            return
        try:
            out = self.export_png(path)
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            self._set_status(f"{type(exc).__name__}: {exc}", error=True)
            return
        self._set_status(f"exported {out}", error=False)

    def _on_open_settings_clicked(self) -> None:
        """Open Settings button: invoke the ``on_open_settings`` callback (the
        app's ``open_settings``) — the user then edits the locations in
        the dialog's Locations section."""
        if self._on_open_settings is not None:
            self._on_open_settings()

    # -- worker thread ---------------------------------------------------------------------

    def _compute(self) -> _RenderOutcome:
        """The pure render computation, run on the worker thread: resolve the
        settings, build the model, render the PNG. Never raises — every
        failure becomes an outcome kind (shown inline, never a crash)."""
        try:
            settings = resolve_settings(self._settings)
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            return _RenderOutcome("error", f"{type(exc).__name__}: {exc}")
        if settings is None or _site_unset(settings):
            # the normal fresh-install case: no observing site yet — an
            # actionable placeholder, not a raw error (issue 03)
            return _RenderOutcome(
                "unset",
                "the observing site is not set — open Settings and add a "
                "location with a latitude and longitude (Locations section)",
            )
        try:
            site = Site.from_settings(settings)
            night = self._resolve_night(site)
            entries = self._queue_controller.entries
            if not entries:
                return _RenderOutcome("empty", "queue is empty")
            model = build_timeline(entries, site, night)
            png = render_timeline_png(model)
        except Exception as exc:  # noqa: BLE001 - shown inline, never crash the view
            return _RenderOutcome("error", f"{type(exc).__name__}: {exc}")
        return _RenderOutcome("ok", model=model, night=night, png=png)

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
        widget (destroyed meanwhile) cannot crash the main loop (the
        ticket-05..09 review lesson)."""
        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("visibility view callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the queue (the GTK original removed its
        listener on destroy)."""
        self._queue_controller.remove_listener(self._on_queue_event)

    # -- rendering ---------------------------------------------------------------------

    def _resolve_night(self, site: Site) -> datetime.date:
        """The night date: the constructor's ``night`` when set, else TODAY at
        the site's timezone."""
        if self._night is not None:
            if isinstance(self._night, datetime.datetime):
                return self._night.date()
            if isinstance(self._night, datetime.date):
                return self._night
            raise VisibilityError(f"night must be a date/datetime, got {self._night!r}")
        return datetime.datetime.now(site.tzinfo()).date()

    def _apply(self, outcome: _RenderOutcome) -> None:
        """Apply a render outcome on the main thread: the plot or the
        placeholder, the suggested-order list, the night label and the
        status line."""
        if outcome.kind == "ok":
            model = outcome.model
            night = outcome.night
            assert model is not None and night is not None
            self._model = model
            self._night_used = night
            self._png_bytes = outcome.png
            self._canvas.set_png(outcome.png)
            self._stack.setCurrentWidget(self._canvas)
            self._open_settings_button.setVisible(False)
            self._night_label.setText(
                f"night of {night.isoformat()} · {model.site.timezone}"
            )
            self._rebuild_suggested_list(suggested_labels(model))
            identity = tuple(range(len(model.order)))
            self._apply_button.setEnabled(model.order != identity)
            self._set_status(self._summary(model), error=False)
            return
        if outcome.kind == "empty":
            self._show_placeholder(
                "The queue is empty — add targets above to see the night timeline",
                outcome.status,
                error=False,
            )
        elif outcome.kind == "unset":
            self._show_placeholder(
                "Set your observing site to see the night timeline",
                outcome.status,
                error=False,
                show_open_settings=True,
            )
        else:
            self._show_placeholder("Timeline unavailable", outcome.status, error=True)

    def _show_placeholder(
        self,
        placeholder_text: str,
        status_text: str,
        *,
        error: bool,
        show_open_settings: bool = False,
    ) -> None:
        """Reset the render state and show the placeholder page + status.

        ``show_open_settings`` reveals the placeholder's Open Settings button
        (only when an ``on_open_settings`` callback was given — otherwise the
        button stays hidden)."""
        self._model = None
        self._night_used = None
        self._png_bytes = b""
        self._canvas.clear()
        self._stack.setCurrentWidget(self._placeholder_page)
        self._placeholder_label.setText(placeholder_text)
        self._open_settings_button.setVisible(
            show_open_settings and self._on_open_settings is not None
        )
        self._rebuild_suggested_list(())
        self._apply_button.setEnabled(False)
        self._night_label.setText("")
        self._set_status(status_text, error=error)

    def _summary(self, model: TimelineModel) -> str:
        """The one-line status summary of a rendered model."""
        twilight = model.twilight
        if twilight.astro_start is not None and twilight.astro_end is not None:
            twilight_text = (
                f"astro dusk {format_local(model.site, twilight.astro_start)} · "
                f"dawn {format_local(model.site, twilight.astro_end)}"
            )
        else:
            twilight_text = "no astronomical twilight (polar day/night)"
        alt = model.moon.alt.to_value(u.deg)
        phase = model.moon.phase.to_value(u.dimensionless_unscaled)
        moon_text = f"moon {float(phase[int(np.argmax(alt))]) * 100.0:.0f}%" if alt.size else "moon —"
        return f"{len(model.curves)} target(s) · {twilight_text} · {moon_text}"

    def _rebuild_suggested_list(self, labels: tuple[str, ...]) -> None:
        """Rebuild the suggested-order list rows: ``"1. name"`` per entry."""
        self._suggested_list.clear()
        for i, label in enumerate(labels):
            self._suggested_list.addItem(f"{i + 1}. {label}")

    def _set_status(self, text: str, *, error: bool) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)


def _is_unset_setting(value: Any) -> bool:
    """Whether one site setting value means "unset": missing/``None`` or an
    empty/whitespace-only string. A numeric ``0`` (e.g. latitude 0.0 at the
    equator) is a SET value, not unset."""
    if value is None:
        return True
    return isinstance(value, str) and not value.strip()


def _site_unset(settings: Mapping[str, Any]) -> bool:
    """Whether the observing site is unset in a resolved settings mapping —
    i.e. the DEFAULT location's latitude or longitude is missing/empty (the
    actionable "open Settings" case, as opposed to a malformed site value,
    which :meth:`Site.from_settings` reports as a :class:`VisibilityError`).

    The default location is resolved from the ``locations`` list +
    ``default_location`` name (multi-location ticket 01,
    :func:`~seestar_controller.visibility.site.default_location_entry`); a
    mapping without ``locations`` falls back to the legacy flat ``site_*``
    keys (schema v1, migration path)."""
    if not isinstance(settings, Mapping):
        return False
    try:
        entry = default_location_entry(settings)
    except VisibilityError:
        return False  # malformed default name -> from_settings reports the error
    if entry is None:
        # legacy flat site keys (schema v1)
        return _is_unset_setting(settings.get(SITE_LATITUDE_KEY)) or _is_unset_setting(
            settings.get(SITE_LONGITUDE_KEY)
        )
    return _is_unset_setting(entry.get("latitude")) or _is_unset_setting(entry.get("longitude"))


__all__ = [
    "TimelineCanvas",
    "VisibilityView",
    "qpixmap_from_png",
]
