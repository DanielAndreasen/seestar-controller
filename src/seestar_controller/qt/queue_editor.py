"""The plan-queue editor widget — the PySide6 port of
:mod:`seestar_controller.observing.queue_editor` (pyside6-migration ticket
01).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.observing.queue` / :mod:`.queue_controller`) or
eagerly by the package ``__init__`` — the pure layer stays toolkit-free and
headless-testable (see ``tests/test_pyside6_boundary.py``).

:class:`QueueEditor` is a thin observer over a pure
:class:`~seestar_controller.observing.queue_controller.PlanQueueController`
(the app owns one shared instance; the Observe view gets it from the app):

- a scrollable list of the queued entries, one row each showing
  ``entry.describe()`` — ``name (ra, dec) | mosaic | exp | gain`` — with
  per-row **up / down / duplicate / remove** buttons driving the controller's
  reorder/remove/duplicate ops (buttons, not drag-and-drop — simpler and
  testable). Planning mode (planning-mode ticket 01): when the Observe view
  sets a :class:`~seestar_controller.observing.planning.SchedulePlan` via
  :meth:`QueueEditor.set_plan`, each row additionally shows the job's
  **duration** and its **estimated start–end clock times**
  (``duration | HH:MM–HH:MM``, with ⚠/✕ markers for jobs shortened/dropped
  by the sunrise limit);
- an **Add** area: a name :class:`QLineEdit` + a **Resolve** button (calls
  the controller's ``resolve_name`` — the catalog via the resolver — and
  shows the result or the error inline in the status label). Clicking
  Resolve **immediately invalidates the previous resolution**
  (``_resolved = None``, a "resolving <name>…" status, Add disabled while the
  slow lookup is in flight), so Add can never enqueue the stale target;
  RA/Dec :class:`QLineEdit` fields (validated live through the catalog's
  ``parse_ra``/``parse_dec`` when Add is clicked), a mosaic checkbox with
  pan/tilt spin boxes, and exposure/gain spin boxes — all with the
  validated ranges (exposure 1-60 s, gain 0-100, mosaic 0-10 deg, mirroring
  the link's stacking contract) — plus the planning-mode **duration** spin
  (minutes, 1 min – 24 h) stored on the entry as ``duration_s``;
- the **Add** button: name XOR RA/Dec (both given -> inline error); a name
  is added ONLY when Resolve succeeded for that exact name (a name mismatch
  or a failed/missing resolution -> inline "resolve first" error, nothing
  queued — the stale coord is never used), RA/Dec adds a coord entry.
  Validation failures show inline in the status label and add nothing.

The editor re-renders the list on every queue-changed event (it registers as
a controller listener), so all edits — from this widget or anywhere else —
show up.

ui-layout ticket 02: ``read_only=True`` turns the editor into the Status
page's read-only plan/queue PREVIEW — the entry list (with the estimated
schedule when one is set via :meth:`set_plan`) renders as label-only rows,
and the whole add area (name/RA/Dec, parameters, Resolve/Add buttons,
status line) is hidden; the queue is then edited on the Plan page only.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.observing.planning import (
    JOB_DROPPED,
    JOB_SHORTENED,
    SchedulePlan,
    format_clock,
)
from seestar_controller.observing.queue import (
    DEFAULT_EXPOSURE_S,
    DEFAULT_GAIN,
    EXPOSURE_MAX_S,
    EXPOSURE_MIN_S,
    GAIN_MAX,
    GAIN_MIN,
    MOSAIC_MAX_DEG,
    MOSAIC_MIN_DEG,
    QueueError,
    format_duration,
)
from seestar_controller.observing.queue_controller import PlanQueueController

#: Planning-mode duration spin range, in MINUTES (planning-mode ticket 01:
#: jobs are planned in minutes/hours — "A 1.5h → B 15min"); stored on the
#: entry as ``duration_s`` (seconds).
DURATION_MIN_MINUTES = 1.0
DURATION_MAX_MINUTES = 24.0 * 60.0
DEFAULT_DURATION_MINUTES = 60.0

#: Per-row button spec: (key, text, tooltip).
_ROW_BUTTONS: tuple[tuple[str, str, str], ...] = (
    ("up", "↑", "Move up"),
    ("down", "↓", "Move down"),
    ("duplicate", "⧉", "Duplicate"),
    ("remove", "✕", "Remove"),
)

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "success": "color: #2ec27e;",
    "dim": "color: #9a9996;",
}


class QueueEditor(QWidget):
    """The plan-queue editor: entry list + add area, driven by a pure
    :class:`~.queue_controller.PlanQueueController`.

    Constructed with the controller (the app passes its shared instance; a
    fresh one is created when omitted, so the widget also works standalone).
    """

    def __init__(
        self,
        controller: PlanQueueController | None = None,
        *,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = (
            controller if controller is not None else PlanQueueController()
        )
        #: ui-layout ticket 02: read-only mode (the Status page's plan/queue
        #: preview) — label-only rows, the add area hidden
        self._read_only = bool(read_only)
        #: the last successful Resolve of the name field: (name, coord);
        #: cleared at the START of every Resolve click (ticket 06) so Add can
        #: never enqueue the stale target
        self._resolved: tuple[str, J2000Coord] | None = None
        #: True while a Resolve lookup is in flight (Add is gated meanwhile)
        self._resolving: bool = False
        #: per-row buttons, rebuilt with the list: list of {key: QPushButton}
        self._row_buttons: list[dict[str, QPushButton]] = []
        #: per-row label widgets, rebuilt with the list
        self._row_labels: list[QLabel] = []
        #: the last status kind: "error" / "success" / "dim" (test hook,
        #: mirrors the GTK version's css classes)
        self._status_kind: str = "dim"
        #: the current estimated schedule (planning mode, ticket 01), set via
        #: :meth:`set_plan` by the Observe view; the row labels then show the
        #: job duration + estimated start–end clock times. None = no schedule
        #: (rows render plain ``entry.describe()``)
        self._plan: SchedulePlan | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        # --- the queue list ---------------------------------------------------
        self._list_container = QWidget()
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(4)
        scrolled = QScrollArea()
        scrolled.setWidgetResizable(True)
        scrolled.setMinimumHeight(180)
        scrolled.setFrameShape(QScrollArea.Shape.StyledPanel)
        scrolled.setWidget(self._list_container)
        layout.addWidget(scrolled)

        # --- add area: name / RA / Dec ----------------------------------------
        group = QGroupBox("Add target")
        self._add_group = group
        form = QFormLayout(group)
        self._name_entry = QLineEdit()
        self._name_entry.setPlaceholderText("catalog, e.g. 'M 42'")
        self._ra_entry = QLineEdit()
        self._ra_entry.setPlaceholderText("hours: '5.5881' or '5h35m19s'")
        self._dec_entry = QLineEdit()
        self._dec_entry.setPlaceholderText("degrees: '-5.39' or '-5°23′28″'")
        form.addRow("Name", self._name_entry)
        form.addRow("RA", self._ra_entry)
        form.addRow("Dec", self._dec_entry)
        layout.addWidget(group)

        # --- add area: mosaic / exposure / gain -------------------------------
        controls = QGroupBox("Parameters")
        self._controls_group = controls
        controls_layout = QHBoxLayout(controls)
        self._mosaic_switch = QCheckBox("Mosaic")
        self._mosaic_switch.setToolTip("Mosaic framing on/off")
        self._mosaic_switch.toggled.connect(self._on_mosaic_toggled)
        controls_layout.addWidget(self._mosaic_switch)
        self._pan_spin = self._make_spin(MOSAIC_MIN_DEG, MOSAIC_MAX_DEG, 0.0, digits=1, suffix="° pan")
        self._tilt_spin = self._make_spin(MOSAIC_MIN_DEG, MOSAIC_MAX_DEG, 0.0, digits=1, suffix="° tilt")
        self._pan_spin.setEnabled(False)
        self._tilt_spin.setEnabled(False)
        controls_layout.addWidget(self._pan_spin)
        controls_layout.addWidget(self._tilt_spin)
        self._exposure_spin = self._make_spin(
            EXPOSURE_MIN_S, EXPOSURE_MAX_S, DEFAULT_EXPOSURE_S, digits=1, suffix=" s"
        )
        self._gain_spin = QSpinBox()
        self._gain_spin.setRange(GAIN_MIN, GAIN_MAX)
        self._gain_spin.setValue(DEFAULT_GAIN)
        # planning mode (ticket 01): the per-job duration in minutes
        self._duration_spin = self._make_spin(
            DURATION_MIN_MINUTES, DURATION_MAX_MINUTES, DEFAULT_DURATION_MINUTES, digits=1,
            suffix=" min",
        )
        self._duration_spin.setToolTip(
            "Planning mode: how long this job observes (the estimated start/end "
            "times in the list are computed from it)"
        )
        controls_layout.addWidget(QLabel("Exposure"))
        controls_layout.addWidget(self._exposure_spin)
        controls_layout.addWidget(QLabel("Gain"))
        controls_layout.addWidget(self._gain_spin)
        controls_layout.addWidget(QLabel("Duration"))
        controls_layout.addWidget(self._duration_spin)
        controls_layout.addStretch(1)
        layout.addWidget(controls)

        # --- add area: Resolve + Add buttons + inline status --------------------
        buttons_row = QWidget()
        self._buttons_row = buttons_row
        buttons = QHBoxLayout(buttons_row)
        buttons.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._resolve_button = QPushButton("Resolve")
        self._resolve_button.setToolTip("Resolve the name via the catalog")
        self._resolve_button.clicked.connect(self._on_resolve_clicked)
        self._add_button = QPushButton("Add to queue")
        self._add_button.clicked.connect(self._on_add_clicked)
        buttons.addWidget(self._resolve_button)
        buttons.addWidget(self._add_button)
        layout.addWidget(buttons_row)
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)
        layout.addStretch(1)

        # ui-layout ticket 02: in read-only mode (the Status page's queue
        # preview) the whole add area is hidden — the list is label-only
        if self._read_only:
            self._add_group.setVisible(False)
            self._controls_group.setVisible(False)
            self._buttons_row.setVisible(False)
            self._status_label.setVisible(False)

        self._controller.add_listener(self._on_queue_changed)
        self._rebuild()

    # -- construction helpers -----------------------------------------------------

    @staticmethod
    def _make_spin(
        lower: float, upper: float, value: float, *, digits: int, suffix: str = ""
    ) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(lower, upper)
        spin.setValue(value)
        spin.setDecimals(digits)
        spin.setSingleStep(1.0 if digits == 0 else 0.5)
        if suffix:
            spin.setSuffix(suffix)
        return spin

    # -- public helpers (also used by the widget tests) --------------------------------

    @property
    def controller(self) -> PlanQueueController:
        """The pure-layer plan-queue controller backing this editor."""
        return self._controller

    @property
    def read_only(self) -> bool:
        """Whether this editor is the read-only preview (ui-layout ticket
        02 — the Status page's plan/queue preview; the add area is hidden
        and the rows are label-only)."""
        return self._read_only

    @property
    def name_entry(self) -> QLineEdit:
        return self._name_entry

    @property
    def ra_entry(self) -> QLineEdit:
        return self._ra_entry

    @property
    def dec_entry(self) -> QLineEdit:
        return self._dec_entry

    @property
    def mosaic_switch(self) -> QCheckBox:
        return self._mosaic_switch

    @property
    def pan_spin(self) -> QDoubleSpinBox:
        return self._pan_spin

    @property
    def tilt_spin(self) -> QDoubleSpinBox:
        return self._tilt_spin

    @property
    def exposure_spin(self) -> QDoubleSpinBox:
        return self._exposure_spin

    @property
    def gain_spin(self) -> QSpinBox:
        return self._gain_spin

    @property
    def duration_spin(self) -> QDoubleSpinBox:
        """The planning-mode per-job duration spin (minutes)."""
        return self._duration_spin

    @property
    def plan(self) -> SchedulePlan | None:
        """The current estimated schedule shown in the rows, if any."""
        return self._plan

    def set_plan(self, plan: SchedulePlan | None) -> None:
        """Set the estimated schedule (planning mode) rendered into the rows
        (job duration + estimated start–end), then re-render. ``None``
        renders plain ``entry.describe()`` rows."""
        self._plan = plan
        self._rebuild()

    @property
    def resolve_button(self) -> QPushButton:
        return self._resolve_button

    @property
    def add_button(self) -> QPushButton:
        return self._add_button

    @property
    def status_label(self) -> QLabel:
        return self._status_label

    @property
    def status_kind(self) -> str:
        """The last status kind: "error" / "success" / "dim"."""
        return self._status_kind

    def row_count(self) -> int:
        """The number of entry rows currently rendered."""
        return len(self._row_buttons)

    def row_label(self, index: int) -> str:
        """The label text of the row at ``index``."""
        return self._row_labels[index].text()

    def click_row_button(self, index: int, key: str) -> None:
        """Click the per-row button ``key`` ('up'/'down'/'duplicate'/'remove')
        of the row at ``index``."""
        self._row_buttons[index][key].click()

    # -- rendering ----------------------------------------------------------------------

    def _on_queue_changed(self, event) -> None:
        """Controller listener: the queue changed -> re-render the list."""
        self._rebuild()

    def _rebuild(self) -> None:
        """Re-render the entry list from the controller's snapshot."""
        while (item := self._list_layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._row_buttons = []
        self._row_labels = []
        for index, entry in enumerate(self._controller.entries):
            self._list_layout.addWidget(self._make_row(index, entry))
        self._list_layout.addStretch(1)

    def _row_text(self, index: int, entry) -> str:
        """The row label: ``entry.describe()`` plus — when a schedule is set
        (planning mode, ticket 01) — the job duration and the estimated
        start–end clock times, with a warning marker for sunrise-clamped
        jobs."""
        text = entry.describe()
        if self._plan is None or index >= len(self._plan.jobs):
            return text
        job = self._plan.jobs[index]
        text += f" | {format_duration(job.duration_s)}"
        text += f" | {format_clock(job.start)}–{format_clock(job.end)}"
        if job.status == JOB_SHORTENED:
            text += " ⚠"
        elif job.status == JOB_DROPPED:
            text += " ✕"
        return text

    def _make_row(self, index: int, entry) -> QWidget:
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(12, 6, 12, 6)
        label = QLabel(self._row_text(index, entry))
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row_layout.addWidget(label, stretch=1)
        buttons: dict[str, QPushButton] = {}
        if self._read_only:
            # ui-layout ticket 02: the read-only queue preview has no
            # per-row buttons — the queue is edited on the Plan page
            self._row_buttons.append(buttons)
            self._row_labels.append(label)
            return row
        ops = {
            "up": lambda i=index: self._controller.move_up(i),
            "down": lambda i=index: self._controller.move_down(i),
            "duplicate": lambda i=index: self._controller.duplicate(i),
            "remove": lambda i=index: self._controller.remove(i),
        }
        for key, text, tooltip in _ROW_BUTTONS:
            button = QPushButton(text)
            button.setToolTip(tooltip)
            button.clicked.connect(lambda _checked=False, op=ops[key]: op())
            row_layout.addWidget(button)
            buttons[key] = button
        self._row_buttons.append(buttons)
        self._row_labels.append(label)
        return row

    # -- add area ------------------------------------------------------------------------

    def _on_mosaic_toggled(self, active: bool) -> None:
        self._pan_spin.setEnabled(active)
        self._tilt_spin.setEnabled(active)

    def _current_mosaic(self):
        if not self._mosaic_switch.isChecked():
            return False
        return (self._pan_spin.value(), self._tilt_spin.value())

    def _set_status(self, text: str, *, error: bool, dim: bool = False) -> None:
        self._status_label.setText(text)
        if error:
            self._status_kind = "error"
        elif dim or not text:
            self._status_kind = "dim"
        else:
            self._status_kind = "success"
        self._status_label.setStyleSheet(_STATUS_STYLES[self._status_kind])

    def _on_resolve_clicked(self) -> None:
        """Resolve button: invalidate the previous resolution FIRST (ticket
        06), then look the name up via the controller (catalog) and show the
        result — or the error — inline. While the (slow) lookup is in flight
        ``_resolved`` is None and the Add button is disabled, so a quick
        Add can never enqueue the stale target."""
        name = self._name_entry.text().strip()
        if not name:
            self._resolved = None
            self._set_status("enter a name to resolve first", error=True)
            return
        # invalidate the previous resolution immediately: the lookup below is
        # slow (catalog) and Add must not reuse the old coord meanwhile
        self._resolved = None
        self._resolving = True
        self._add_button.setEnabled(False)
        self._set_status(f"resolving {name}…", error=False, dim=True)
        try:
            coord = self._controller.resolve_name(name)
        except QueueError as exc:
            self._set_status(str(exc), error=True)
            return
        finally:
            self._resolving = False
            self._add_button.setEnabled(True)
        self._resolved = (name, coord)
        self._set_status(
            f"{name} → RA {coord.ra_hours:.4f}h Dec {coord.dec_deg:+.4f}°", error=False
        )

    def _on_add_clicked(self) -> None:
        """Add button: name XOR RA/Dec -> add through the controller; inline
        errors on validation failure (nothing is added then). A name is added
        only when Resolve succeeded for that exact name (ticket 06) — a
        mismatch or missing/failed resolution errors with "resolve first" and
        queues nothing, so a stale ``_resolved`` can never be added."""
        name = self._name_entry.text().strip()
        ra = self._ra_entry.text().strip()
        dec = self._dec_entry.text().strip()
        mosaic = self._current_mosaic()
        exposure_s = self._exposure_spin.value()
        gain = int(self._gain_spin.value())
        # planning mode (ticket 01): the per-job duration in minutes -> seconds
        duration_s = self._duration_spin.value() * 60.0
        try:
            if name and (ra or dec):
                raise QueueError("give either a name or RA/Dec, not both")
            if ra or dec:
                if not (ra and dec):
                    raise QueueError("RA and Dec must be given together")
                entry = self._controller.add_by_coords(
                    ra, dec, mosaic=mosaic, exposure_s=exposure_s, gain=gain,
                    duration_s=duration_s,
                )
                coord = entry.coord
                if coord is None:  # defensive: add_by_coords always sets coord
                    raise QueueError("added entry has no coordinates")
                self._set_status(
                    f"added RA {coord.ra_hours:.4f}h Dec {coord.dec_deg:+.4f}°",
                    error=False,
                )
            elif name:
                if self._resolving:
                    raise QueueError(f"still resolving {name!r} — wait for the catalog answer")
                if self._resolved is None or self._resolved[0] != name:
                    raise QueueError(f"resolve {name!r} first — no resolved coordinates for it")
                entry = self._controller.add_resolved(
                    name,
                    self._resolved[1],
                    mosaic=mosaic,
                    exposure_s=exposure_s,
                    gain=gain,
                    duration_s=duration_s,
                )
                self._set_status(f"added {entry.describe()}", error=False)
            else:
                raise QueueError("enter a target name or RA/Dec first")
        except QueueError as exc:
            self._set_status(str(exc), error=True)
            return
        # success: clear the target fields (parameters stay for the next entry)
        self._name_entry.setText("")
        self._ra_entry.setText("")
        self._dec_entry.setText("")
        self._resolved = None
