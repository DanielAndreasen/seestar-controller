"""The Enhance-editor widget — the PySide6 port of
:mod:`seestar_controller.enhance.enhance_view` (pyside6-migration ticket 03,
porting image-enhance tickets 03 + 04 plus the astrometry ticket-03 solve
panel wiring of :mod:`seestar_controller.ui.views.EnhanceView`).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.enhance.editor_controller` /
:mod:`.viewer_controller` / :mod:`.pipeline` / …) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- :class:`EnhanceEditor` — the port of
  :class:`~seestar_controller.enhance.enhance_view.EnhanceEditor`:
  - **left pane** — the :class:`~seestar_controller.qt.viewer.EntryListWidget`
    (the project's listed entries + Refresh + "Show all frames" + status)
    and below it the **per-op parameter sliders**: one :class:`QGroupBox` per
    pipeline op (from the :data:`~seestar_controller.enhance.ops.OPS` registry
    + the params dataclass fields), a :class:`QSlider` per numeric param
    (ranges from :data:`PARAM_RANGES`, mapped onto the slider's int range via
    the digits scale), a :class:`QComboBox` per kind/mode/method param
    (:data:`PARAM_CHOICES`), and three sliders for the ``gains`` tuple. Every
    control calls
    :meth:`~seestar_controller.enhance.editor_controller.EditorController.set_param`
    on change (the controller debounces the re-render);
  - **right pane** — the **before/after preview**: a :class:`QStackedWidget`
    with the original ("before") and enhanced ("after")
    :class:`~seestar_controller.qt.viewer.ImageCanvas`\\ s fed from the editor
    snapshot's ``original_preview`` / ``enhanced_preview`` (PIL ->
    :func:`~seestar_controller.qt.viewer.qpixmap_from_pil`), switched by a
    **Before** toggle button, over a placeholder page; plus the
    **Undo** / **Redo** / **Reset** buttons (sensitivity from
    ``can_undo`` / ``can_redo``) and a busy :class:`QProgressBar` shown while
    ``rendering``;
  - ticket 04's persistence buttons in the toolbar: **Save enhanced**,
    **Save preset**, **Export PNG** / **Export JPEG** (a
    :class:`QFileDialog` save dialog — synchronous in Qt, so the chosen path
    is already on the main thread; the export itself is still marshalled
    through the editor controller's ``invoke_on_main`` before
    :meth:`~seestar_controller.enhance.editor_controller.EditorController.export`
    runs);
  - the two panes sit in a :class:`QSplitter` (the Qt counterpart of the GTK
    ``Gtk.Paned``).
- :class:`SolvePanel` — the port of the astrometry ticket-03
  :class:`~seestar_controller.astrometry.view.SolvePanel` wired into the
  Enhance page below the editor: the open stack's label, a **Solve** button
  running
  :meth:`~seestar_controller.astrometry.controller.SolveController.solve_open_stack`
  on a daemon worker thread (the completion is marshalled back onto the Qt
  main thread through :func:`seestar_controller.qt.viewer.invoke_on_main` —
  a zero-timer WITH the ``QApplication`` as context object), an **Export
  annotated PNG** button (:class:`QFileDialog`; the programmatic
  :meth:`SolvePanel.export_annotated_to` drives the same write without the
  dialog), and a status label. Outcomes are reported through the optional
  ``show_toast(title)`` callable (the window passes its toast presenter);
- :class:`EnhancePage` — the port of
  :class:`~seestar_controller.ui.views.EnhanceView`: the editor plus the
  solve panel, driven by the four shared pure controllers (viewer / editor /
  crossmatch / solve — the app passes them via
  :func:`seestar_controller.qt.views.build_view`; fresh ones are created
  when omitted, so the page also constructs standalone). Below the solve
  panel sits the **cross-match overlay panel** (pyside6-migration ticket 08
  — :class:`~seestar_controller.qt.gaia_overlay_view.CrossmatchOverlayView`:
  radius / G-limit controls + Cross-match button + the annotated stack of
  the open stack), driven by the shared
  :class:`~seestar_controller.gaia.overlay.CrossmatchController`.

The widgets re-render on every frozen
:class:`~seestar_controller.enhance.editor_controller.EditorSnapshot` /
:class:`~seestar_controller.enhance.viewer_controller.ViewerSnapshot` /
:class:`~seestar_controller.astrometry.controller.SolveSnapshot`; listener
calls that arrive from a worker thread are marshalled onto the Qt main thread
(:func:`seestar_controller.qt.viewer.invoke_on_main`). The widgets never
block the main loop — the renders run on the editor controller's worker
thread and land via its ``invoke_on_main``.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.astrometry.controller import (
    SolveController,
    SolveSnapshot,
)
from seestar_controller.enhance.editor_controller import (
    EditorController,
    EditorSnapshot,
)
from seestar_controller.enhance.fits_io import EnhanceError
from seestar_controller.enhance.ops import (
    BACKGROUND_METHODS,
    STRETCH_KINDS,
    WB_MODES,
)
from seestar_controller.enhance.pipeline import Pipeline
from seestar_controller.enhance.viewer_controller import (
    ViewerController,
    ViewerSnapshot,
)
from seestar_controller.gaia.overlay import CrossmatchController

from .gaia_overlay_view import CrossmatchOverlayView
from .viewer import (
    EntryListWidget,
    ImageCanvas,
    _direct_invoke,
    invoke_on_main,
    qpixmap_from_pil,
)

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructors take an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: Left-pane width at construction (pixels; the user can drag the splitter).
LEFT_PANE_POSITION = 380

#: Slider width request (pixels).
SLIDER_WIDTH = 180

#: Choice-valued params (field name -> the allowed values) rendered as a
#: :class:`QComboBox` instead of a slider.
PARAM_CHOICES: dict[str, tuple[str, ...]] = {
    "kind": STRETCH_KINDS,
    "mode": WB_MODES,
    "method": BACKGROUND_METHODS,
}

#: Numeric param slider ranges: ``(op_name, field_name) -> (lower, upper,
#: step, digits)``. The ``gains`` entry is the PER-CHANNEL range (the tuple
#: field gets one slider per channel).
PARAM_RANGES: dict[tuple[str, str], tuple[float, float, float, int]] = {
    ("stretch", "sigma"): (0.1, 100.0, 0.1, 2),
    ("stretch", "bins"): (2, 65536, 1, 0),
    ("denoise", "strength"): (0.0, 1.0, 0.01, 2),
    ("denoise", "radius"): (1, 64, 1, 0),
    ("sharpen", "amount"): (0.0, 3.0, 0.01, 2),
    ("sharpen", "radius"): (1, 64, 1, 0),
    ("white_balance", "gains"): (0.1, 5.0, 0.05, 2),
    ("background", "degree"): (0, 10, 1, 0),
}

#: Channel labels for tuple-valued params (``gains``).
GAINS_CHANNELS = ("r", "g", "b")

#: The toast callable signature: ``show_toast(title: str) -> None``.
ShowToast = Callable[[str], None]


class EnhanceEditor(QWidget):
    """The Enhance-view editor: entry list (stacks + file-based mosaics by
    default, newest-first; subs/enhanced behind the "show all" toggle) +
    per-op sliders on the left, before/after preview + undo/redo/reset +
    persistence buttons on the right.

    Constructed with the two controllers (the app passes its shared
    instances; fresh ones are created when omitted, so the widget also works
    standalone).
    """

    def __init__(
        self,
        viewer_controller: ViewerController | None = None,
        editor_controller: EditorController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._viewer_controller = (
            viewer_controller if viewer_controller is not None else ViewerController()
        )
        self._editor_controller = (
            editor_controller
            if editor_controller is not None
            else EditorController(
                self._viewer_controller,
                invoke_on_main=invoke_on_main,
            )
        )
        self._invoke_on_main = invoke_on_main or _direct_invoke
        self._main_thread_id = threading.get_ident()
        self._updating = False  # guard against programmatic signal loops
        self._rendered_pipeline: Pipeline | None = None
        self._sliders: dict[tuple[str, str], QSlider] = {}
        self._slider_meta: dict[tuple[str, str], float] = {}
        self._value_labels: dict[tuple[str, str], QLabel] = {}
        self._dropdowns: dict[tuple[str, str], QComboBox] = {}
        self._shown_original: Any = None
        self._shown_enhanced: Any = None
        self._viewer_snapshot: ViewerSnapshot | None = None

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter
        splitter.addWidget(self._build_left_pane())
        splitter.addWidget(self._build_right_pane())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([LEFT_PANE_POSITION, 640])

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

        self._viewer_controller.add_listener(self._on_viewer_snapshot)
        self._editor_controller.add_listener(self._on_editor_snapshot)
        self._on_viewer_snapshot(self._viewer_controller.snapshot)
        self._on_editor_snapshot(self._editor_controller.snapshot)

    # -- construction ------------------------------------------------------------

    def _build_left_pane(self) -> QWidget:
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        self._entries = EntryListWidget(self._viewer_controller)
        left_layout.addWidget(self._entries)

        enhance_heading = QLabel("Enhance")
        enhance_heading.setContentsMargins(12, 0, 12, 0)
        enhance_heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        left_layout.addWidget(enhance_heading)

        self._sliders_widget = QWidget()
        self._sliders_layout = QVBoxLayout(self._sliders_widget)
        self._sliders_layout.setContentsMargins(12, 0, 12, 12)
        self._sliders_layout.setSpacing(12)
        self._sliders_layout.addStretch(1)
        sliders_scrolled = QScrollArea()
        sliders_scrolled.setWidgetResizable(True)
        sliders_scrolled.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        sliders_scrolled.setWidget(self._sliders_widget)
        left_layout.addWidget(sliders_scrolled, stretch=1)
        return left

    def _build_right_pane(self) -> QWidget:
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)

        # toolbar: before/after toggle + undo/redo/reset + persistence + busy
        toolbar = QHBoxLayout()
        self._before_after_toggle = QToolButton()
        self._before_after_toggle.setText("Before")
        self._before_after_toggle.setCheckable(True)
        self._before_after_toggle.setToolTip(
            "Show the original (before) instead of the enhanced (after) image"
        )
        self._before_after_toggle.toggled.connect(self._on_before_after_toggled)
        toolbar.addWidget(self._before_after_toggle)
        self._undo_button = QPushButton("Undo")
        self._undo_button.setToolTip("Undo the last parameter change")
        self._undo_button.clicked.connect(lambda _c=False: self._editor_controller.undo())
        toolbar.addWidget(self._undo_button)
        self._redo_button = QPushButton("Redo")
        self._redo_button.setToolTip("Redo the last undone change")
        self._redo_button.clicked.connect(lambda _c=False: self._editor_controller.redo())
        toolbar.addWidget(self._redo_button)
        self._reset_button = QPushButton("Reset")
        self._reset_button.setToolTip("Reset all parameters to the defaults")
        self._reset_button.clicked.connect(lambda _c=False: self._editor_controller.reset())
        toolbar.addWidget(self._reset_button)
        # ticket 04: persistence buttons (save enhanced / save preset / export)
        self._save_enhanced_button = QPushButton("Save enhanced")
        self._save_enhanced_button.setToolTip(
            "Save the enhanced image into the project (the original stack is untouched)"
        )
        self._save_enhanced_button.clicked.connect(self._on_save_enhanced_clicked)
        toolbar.addWidget(self._save_enhanced_button)
        self._save_preset_button = QPushButton("Save preset")
        self._save_preset_button.setToolTip(
            "Save the current parameters as this stack's preset (reapplied on open)"
        )
        self._save_preset_button.clicked.connect(self._on_save_preset_clicked)
        toolbar.addWidget(self._save_preset_button)
        self._export_png_button = QPushButton("Export PNG")
        self._export_png_button.setToolTip("Export the enhanced image as a PNG file")
        self._export_png_button.clicked.connect(
            lambda _c=False: self._on_export_clicked("PNG")
        )
        toolbar.addWidget(self._export_png_button)
        self._export_jpeg_button = QPushButton("Export JPEG")
        self._export_jpeg_button.setToolTip("Export the enhanced image as a JPEG file")
        self._export_jpeg_button.clicked.connect(
            lambda _c=False: self._on_export_clicked("JPEG")
        )
        toolbar.addWidget(self._export_jpeg_button)
        self._spinner = QProgressBar()
        self._spinner.setRange(0, 0)  # busy indicator
        self._spinner.setMaximumWidth(24)
        self._spinner.setVisible(False)
        toolbar.addWidget(self._spinner)
        toolbar.addStretch(1)
        right_layout.addLayout(toolbar)

        # before/after preview stack over a placeholder page
        self._before_canvas = ImageCanvas()
        self._after_canvas = ImageCanvas()
        self._view_stack = QStackedWidget()
        self._view_stack.addWidget(self._before_canvas)  # index 0 ("before")
        self._view_stack.addWidget(self._after_canvas)  # index 1 ("after")
        self._view_stack.setCurrentIndex(1)
        self._placeholder = QLabel("no frame open")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("color: #9a9996; font-size: 16px;")
        self._preview_stack = QStackedWidget()
        self._preview_stack.addWidget(self._placeholder)  # index 0
        self._preview_stack.addWidget(self._view_stack)  # index 1
        self._preview_stack.setCurrentIndex(0)
        self._preview_stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        right_layout.addWidget(self._preview_stack, stretch=1)

        self._info_label = QLabel("")
        self._info_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._info_label.setStyleSheet("color: #9a9996;")
        right_layout.addWidget(self._info_label)
        return right

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> EditorController:
        """The pure-layer editor controller backing this widget."""
        return self._editor_controller

    @property
    def editor_controller(self) -> EditorController:
        """Alias of :attr:`controller`."""
        return self._editor_controller

    @property
    def viewer_controller(self) -> ViewerController:
        """The pure-layer viewer controller (frame list) backing this widget."""
        return self._viewer_controller

    @property
    def splitter(self) -> QSplitter:
        return self._splitter

    @property
    def entries(self) -> EntryListWidget:
        """The left-pane entry list."""
        return self._entries

    @property
    def list_widget(self):
        return self._entries.list_widget

    @property
    def refresh_button(self) -> QPushButton:
        return self._entries.refresh_button

    @property
    def show_all_button(self) -> QCheckBox:
        """The 'Show all frames' check box (the list filter toggle)."""
        return self._entries.show_all_button

    @property
    def status_label(self) -> QLabel:
        return self._entries.status_label

    @property
    def sliders_layout(self) -> QVBoxLayout:
        return self._sliders_layout

    @property
    def view_stack(self) -> QStackedWidget:
        """The before/after preview stack."""
        return self._view_stack

    @property
    def preview_stack(self) -> QStackedWidget:
        """The outer stack (placeholder page / preview page)."""
        return self._preview_stack

    @property
    def before_canvas(self) -> ImageCanvas:
        return self._before_canvas

    @property
    def after_canvas(self) -> ImageCanvas:
        return self._after_canvas

    @property
    def before_after_toggle(self) -> QToolButton:
        return self._before_after_toggle

    @property
    def undo_button(self) -> QPushButton:
        return self._undo_button

    @property
    def redo_button(self) -> QPushButton:
        return self._redo_button

    @property
    def reset_button(self) -> QPushButton:
        return self._reset_button

    @property
    def save_enhanced_button(self) -> QPushButton:
        return self._save_enhanced_button

    @property
    def save_preset_button(self) -> QPushButton:
        return self._save_preset_button

    @property
    def export_png_button(self) -> QPushButton:
        return self._export_png_button

    @property
    def export_jpeg_button(self) -> QPushButton:
        return self._export_jpeg_button

    @property
    def spinner(self) -> QProgressBar:
        return self._spinner

    @property
    def placeholder(self) -> QLabel:
        return self._placeholder

    @property
    def info_label(self) -> QLabel:
        return self._info_label

    def slider_count(self) -> int:
        """The number of parameter sliders currently built (test helper)."""
        return len(self._sliders)

    def slider(self, op_name: str, field: str) -> QSlider:
        """The slider for ``(op_name, field)`` (``gains.r``/``.g``/``.b`` for
        the tuple field) — test helper."""
        return self._sliders[(op_name, field)]

    def dropdown(self, op_name: str, field: str) -> QComboBox:
        """The dropdown for a choice param — test helper."""
        return self._dropdowns[(op_name, field)]

    def op_group_titles(self) -> list[str]:
        """The titles of the per-op slider groups, in order (test helper)."""
        titles = []
        layout = self._sliders_layout
        for index in range(layout.count()):
            item = layout.itemAt(index)
            widget = item.widget() if item is not None else None
            if isinstance(widget, QGroupBox):
                titles.append(widget.title())
        return titles

    def row_count(self) -> int:
        """The number of entry rows currently shown (test helper)."""
        return self._entries.row_count()

    def row_label(self, index: int) -> str:
        """The label of the entry row at ``index`` (test helper)."""
        return self._entries.row_label(index)

    def row_subtitle(self, index: int) -> str:
        """The subtitle of the entry row at ``index`` (test helper)."""
        return self._entries.row_subtitle(index)

    def set_status(self, text: str, *, error: bool) -> None:
        self._entries.set_status(text, error=error)

    # -- slider construction ---------------------------------------------------------

    def _rebuild_sliders(self, pipeline: Pipeline | None) -> None:
        """Rebuild the per-op slider groups from ``pipeline`` (None clears)."""
        self._sliders = {}
        self._slider_meta = {}
        self._value_labels = {}
        self._dropdowns = {}
        while (item := self._sliders_layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        if pipeline is None:
            return
        for op in pipeline.ops:
            group = QGroupBox(op.name)
            form = QFormLayout(group)
            for field in dataclasses.fields(op.params):
                self._add_param_control(
                    form, op.name, field.name, getattr(op.params, field.name)
                )
            self._sliders_layout.addWidget(group)
        self._sliders_layout.addStretch(1)

    def _add_param_control(
        self, form: QFormLayout, op_name: str, field_name: str, value: Any
    ) -> None:
        """Add one control for the param ``(op_name, field_name)`` with current
        ``value`` to ``form``: a combo box for choice params, one slider per
        channel for tuple params, a slider for numeric params."""
        if field_name in PARAM_CHOICES:
            choices = PARAM_CHOICES[field_name]
            dropdown = QComboBox()
            dropdown.addItems(list(choices))
            dropdown.setCurrentIndex(choices.index(value) if value in choices else 0)
            dropdown.currentIndexChanged.connect(
                lambda _i, op=op_name, field=field_name, dd=dropdown: (
                    self._on_dropdown_selected(op, field, dd)
                )
            )
            self._dropdowns[(op_name, field_name)] = dropdown
            form.addRow(field_name, dropdown)
            return
        if isinstance(value, tuple):  # e.g. gains=(r, g, b): one slider per channel
            lower, upper, _step, digits = PARAM_RANGES[(op_name, field_name)]
            for channel, channel_value in zip(GAINS_CHANNELS, value):
                key = (op_name, f"{field_name}.{channel}")
                slider, value_label, scale = self._make_slider(
                    lower, upper, digits, float(channel_value)
                )
                self._sliders[key] = slider
                self._slider_meta[key] = scale
                slider.valueChanged.connect(
                    lambda _v, op=op_name, field=field_name: self._on_gains_changed(
                        op, field
                    )
                )
                row = QHBoxLayout()
                row.addWidget(slider, stretch=1)
                row.addWidget(value_label)
                form.addRow(f"{field_name} {channel}", row)
            return
        if isinstance(value, bool):
            return  # no bool params today — skipped defensively
        if isinstance(value, (int, float)):
            lower, upper, _step, digits = PARAM_RANGES[(op_name, field_name)]
            is_int = isinstance(value, int)
            key = (op_name, field_name)
            slider, value_label, scale = self._make_slider(
                lower, upper, digits, float(value)
            )
            self._sliders[key] = slider
            self._slider_meta[key] = scale
            slider.valueChanged.connect(
                lambda _v, op=op_name, field=field_name, integer=is_int, s=slider: (
                    self._on_scale_changed(op, field, s, integer)
                )
            )
            row = QHBoxLayout()
            row.addWidget(slider, stretch=1)
            row.addWidget(value_label)
            form.addRow(field_name, row)
            return
        # unknown param type: skipped defensively

    def _make_slider(
        self, lower: float, upper: float, digits: int, value: float
    ) -> tuple[QSlider, QLabel, float]:
        """Build a ``(slider, value_label, scale)`` triple for the range
        ``lower`` … ``upper`` with ``digits`` decimals (the slider's int range
        is the value scaled by ``10**digits`` = ``scale``)."""
        scale = float(10**digits)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(round(lower * scale), round(upper * scale))
        slider.setSingleStep(max(1, round(0.01 * scale)))
        slider.setPageStep(max(10, round(0.1 * scale)))
        slider.setValue(round(value * scale))
        slider.setMinimumWidth(SLIDER_WIDTH)
        value_label = QLabel(f"{value:.{digits}f}")
        value_label.setMinimumWidth(48)
        slider.valueChanged.connect(
            lambda v, label=value_label, s=scale, d=digits: label.setText(
                f"{v / s:.{d}f}"
            )
        )
        return slider, value_label, scale

    def _slider_value(self, key: tuple[str, str]) -> float:
        """The float value of the slider stored under ``key``."""
        return self._sliders[key].value() / self._slider_meta[key]

    def _set_slider_value(self, key: tuple[str, str], value: float) -> None:
        """Move the slider stored under ``key`` to ``value`` (the caller
        guards against signal loops via ``_updating``)."""
        self._sliders[key].setValue(round(value * self._slider_meta[key]))

    def _sync_slider_values(self, pipeline: Pipeline) -> None:
        """Move the sliders/dropdowns to ``pipeline``'s param values (guarded
        against signal loops) — used on undo/redo/reset/stack change."""
        self._updating = True
        try:
            for op in pipeline.ops:
                for field in dataclasses.fields(op.params):
                    value = getattr(op.params, field.name)
                    if field.name in PARAM_CHOICES:
                        dropdown = self._dropdowns.get((op.name, field.name))
                        choices = PARAM_CHOICES[field.name]
                        if dropdown is not None and value in choices:
                            dropdown.setCurrentIndex(choices.index(value))
                    elif isinstance(value, tuple):
                        for channel, channel_value in zip(GAINS_CHANNELS, value):
                            key = (op.name, f"{field.name}.{channel}")
                            if key in self._sliders:
                                self._set_slider_value(key, float(channel_value))
                    elif isinstance(value, (int, float)) and not isinstance(value, bool):
                        key = (op.name, field.name)
                        if key in self._sliders:
                            self._set_slider_value(key, float(value))
        finally:
            self._updating = False

    # -- signal handlers ---------------------------------------------------------------

    def _on_scale_changed(
        self, op_name: str, field: str, slider: QSlider | None, is_int: bool
    ) -> None:
        if self._updating or slider is None:
            return
        value: Any = self._slider_value((op_name, field))
        if is_int:
            value = round(value)
        try:
            self._editor_controller.set_param(op_name, **{field: value})
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)

    def _on_gains_changed(self, op_name: str, field: str) -> None:
        if self._updating:
            return
        gains = tuple(
            self._slider_value((op_name, f"{field}.{channel}"))
            for channel in GAINS_CHANNELS
        )
        try:
            self._editor_controller.set_param(op_name, **{field: gains})
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)

    def _on_dropdown_selected(
        self, op_name: str, field: str, dropdown: QComboBox | None
    ) -> None:
        if self._updating or dropdown is None:
            return
        choices = PARAM_CHOICES[field]
        index = dropdown.currentIndex()
        if index < 0 or index >= len(choices):
            return
        try:
            self._editor_controller.set_param(op_name, **{field: choices[index]})
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)

    def _on_before_after_toggled(self, checked: bool) -> None:
        self._view_stack.setCurrentIndex(0 if checked else 1)

    def _on_save_enhanced_clicked(self) -> None:
        try:
            frame = self._editor_controller.save_enhanced()
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)
            return
        self.set_status(f"saved enhanced image: {frame.path}", error=False)

    def _on_save_preset_clicked(self) -> None:
        try:
            preset = self._editor_controller.save_preset()
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)
            return
        self.set_status(
            f"saved preset for stack {preset.frame_id} "
            f"({len(preset.pipeline.get('ops', ()))} ops)",
            error=False,
        )

    def _on_export_clicked(self, fmt: str) -> None:
        """Open a :class:`QFileDialog` save dialog for ``fmt`` ("PNG" / "JPEG")
        — synchronous in Qt, so the chosen path is already on the main
        thread; the export itself goes through :meth:`_marshal` (the app's
        zero-timer marshalling onto the Qt main loop, guarded against a
        destroyed widget) before
        :meth:`~seestar_controller.enhance.editor_controller.EditorController.export`
        runs."""
        suffix = ".png" if fmt == "PNG" else ".jpg"
        path, _selected = QFileDialog.getSaveFileName(
            self,
            f"Export {fmt}",
            f"enhanced{suffix}",
            f"{fmt} image (*{suffix})",
        )
        if not path:
            return  # cancelled
        self._marshal(lambda: self._do_export(path, fmt))

    def _do_export(self, path: str, fmt: str) -> None:
        try:
            written = self._editor_controller.export(path, format=fmt)
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)
            return
        self.set_status(f"exported {written}", error=False)

    # -- rendering ---------------------------------------------------------------------

    def _marshal(self, render: Callable[[], None]) -> None:
        """Run ``render`` on the main thread — directly when already there,
        marshalled through the module-level :func:`invoke_on_main` (a
        zero-timer WITH the ``QApplication`` as context object) when the
        listener was called from a worker thread. The callback is wrapped in
        a ``try/except RuntimeError`` guard at EVERY call site, so a queued
        callback that outlives the widget (destroyed meanwhile) cannot crash
        the main loop (the qa-smoke issue-06 lesson)."""

        def run() -> None:
            try:
                render()
            except RuntimeError:
                logger.debug("enhance editor callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            invoke_on_main(run)

    def _on_viewer_snapshot(self, snapshot: ViewerSnapshot) -> None:
        """Viewer listener: re-render the frame list + selection + status
        (marshalled onto the main thread when called from a worker)."""
        self._marshal(lambda: self._render_viewer(snapshot))

    def _render_viewer(self, snapshot: ViewerSnapshot) -> None:
        self._viewer_snapshot = snapshot
        self._entries.render_snapshot(snapshot)
        if snapshot.error:
            self.set_status(snapshot.error, error=True)
        elif not self._editor_controller.snapshot.error:
            self.set_status("", error=False)

    def _on_editor_snapshot(self, snapshot: EditorSnapshot) -> None:
        """Editor listener: sliders, before/after previews, busy indicator,
        buttons, placeholder, info label, error (marshalled onto the main
        thread when called from a worker)."""
        self._marshal(lambda: self._render_editor(snapshot))

    def _render_editor(self, snapshot: EditorSnapshot) -> None:
        pipeline = snapshot.pipeline
        if pipeline is None:
            if self._rendered_pipeline is not None:
                self._rendered_pipeline = None
                self._rebuild_sliders(None)
        elif self._rendered_pipeline is None or pipeline.names != self._rendered_pipeline.names:
            self._rendered_pipeline = pipeline
            self._rebuild_sliders(pipeline)
        else:
            self._rendered_pipeline = pipeline
            self._sync_slider_values(pipeline)

        # before/after previews
        if snapshot.original_preview is not None and snapshot.original_preview is not self._shown_original:
            self._shown_original = snapshot.original_preview
            try:
                self._before_canvas.set_pixmap(qpixmap_from_pil(snapshot.original_preview))
            except Exception:  # noqa: BLE001 - a bad preview must never break the view
                self._before_canvas.clear()
        if snapshot.enhanced_preview is not None and snapshot.enhanced_preview is not self._shown_enhanced:
            self._shown_enhanced = snapshot.enhanced_preview
            try:
                self._after_canvas.set_pixmap(qpixmap_from_pil(snapshot.enhanced_preview))
            except Exception:  # noqa: BLE001
                self._after_canvas.clear()

        # placeholder: no project / no stack / nothing rendered yet
        viewer = self._viewer_snapshot
        if viewer is not None and viewer.project_name is None:
            self._placeholder.setText("no project — open one in the Projects view")
            self._preview_stack.setCurrentWidget(self._placeholder)
        elif snapshot.stack is None:
            self._placeholder.setText("no frame open — select one on the left")
            self._preview_stack.setCurrentWidget(self._placeholder)
        elif snapshot.original_preview is None and snapshot.enhanced_preview is None:
            self._placeholder.setText("rendering…")
            self._preview_stack.setCurrentWidget(self._placeholder)
        else:
            self._preview_stack.setCurrentWidget(self._view_stack)

        # busy indicator + buttons
        self._spinner.setVisible(snapshot.rendering)
        self._undo_button.setEnabled(snapshot.can_undo)
        self._redo_button.setEnabled(snapshot.can_redo)
        self._reset_button.setEnabled(snapshot.pipeline is not None)
        # ticket 04: the persistence buttons need an open stack
        has_stack = snapshot.stack is not None and snapshot.pipeline is not None
        self._save_enhanced_button.setEnabled(has_stack)
        self._save_preset_button.setEnabled(has_stack)
        self._export_png_button.setEnabled(has_stack)
        self._export_jpeg_button.setEnabled(has_stack)

        # info label
        if snapshot.stack is not None:
            ops = ", ".join(snapshot.pipeline.names) if snapshot.pipeline else ""
            extras = []
            if snapshot.preset_saved:
                extras.append("preset saved")
            if snapshot.saved_frame is not None:
                extras.append(f"saved {snapshot.saved_frame.path}")
            suffix = f" · {' · '.join(extras)}" if extras else ""
            self._info_label.setText(f"{snapshot.stack.label()} · {ops}{suffix}")
        else:
            self._info_label.setText("")

        # inline error
        if snapshot.error:
            self.set_status(snapshot.error, error=True)
        elif self._viewer_snapshot is None or not self._viewer_snapshot.error:
            self.set_status("", error=False)


class SolvePanel(QWidget):
    """The astrometry panel of the Enhance view: open-stack label + Solve +
    Export annotated PNG buttons on top, a status label below — observing a
    :class:`~seestar_controller.astrometry.controller.SolveController`.

    - ``solve_controller`` — the pure-layer solve controller (the app's
      shared one, following the shared viewer controller); a fresh one is
      created when omitted, so the widget also works standalone;
    - ``show_toast`` — an optional ``show_toast(title)`` callable (the window
      passes its toast presenter); solve/export outcomes are reported through
      it when set;
    - ``invoke_on_main`` — marshals worker-thread completions onto the Qt
      main thread (default: :func:`seestar_controller.qt.viewer.invoke_on_main`
      — a zero-timer WITH the ``QApplication`` as context object).
    """

    def __init__(
        self,
        solve_controller: SolveController | None = None,
        *,
        show_toast: ShowToast | None = None,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = (
            solve_controller if solve_controller is not None else SolveController()
        )
        self._show_toast = show_toast
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(6)

        # header row: heading + stack label + Solve + Export annotated PNG
        header = QHBoxLayout()
        heading = QLabel("Astrometry")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        header.addWidget(heading)
        self._stack_label = QLabel("no stack open")
        self._stack_label.setStyleSheet("color: #9a9996;")
        self._stack_label.setToolTip(
            "The stack open in the image viewer (the solve target)"
        )
        header.addWidget(self._stack_label, stretch=1)
        self._solve_button = QPushButton("Solve")
        self._solve_button.setToolTip(
            "Plate-solve the open stack (worker thread): the WCS is "
            "written into the FITS header and persisted in the project"
        )
        self._solve_button.clicked.connect(self._on_solve_clicked)
        header.addWidget(self._solve_button)
        self._export_button = QPushButton("Export annotated PNG")
        self._export_button.setToolTip(
            "Save an annotated PNG of the open stack (star labels + G "
            "mags, FOV rectangle, scale bar)"
        )
        self._export_button.clicked.connect(self._on_export_clicked)
        header.addWidget(self._export_button)
        layout.addLayout(header)

        # status label (status / clean error)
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
        """The pure-layer solve controller backing this panel."""
        return self._controller

    @property
    def solve_controller(self) -> SolveController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def stack_label(self) -> QLabel:
        """The open-stack label."""
        return self._stack_label

    @property
    def solve_button(self) -> QPushButton:
        """The Solve button."""
        return self._solve_button

    @property
    def export_button(self) -> QPushButton:
        """The Export annotated PNG button."""
        return self._export_button

    @property
    def status_label(self) -> QLabel:
        """The status label (status / clean error)."""
        return self._status_label

    @property
    def busy(self) -> bool:
        """True while a worker-thread operation is running."""
        return self._busy

    def export_annotated_to(self, path: str | Path) -> SolveSnapshot:
        """Programmatic export (the same write the save dialog drives): write
        the annotated PNG of the open stack to ``path`` and return the
        controller's snapshot."""
        return self._controller.export_annotated_png(path)

    # -- handlers -------------------------------------------------------------------------

    def _on_solve_clicked(self) -> None:
        """Solve button: plate-solve the open stack on a worker thread; the
        outcome toast fires when the work is done (on the main thread)."""

        def on_done() -> None:
            snapshot = self._controller.snapshot
            if snapshot.error is not None:
                self._toast(f"Solve failed: {snapshot.error}")
            elif snapshot.status is not None:
                self._toast(f"Solved: {snapshot.status}")

        self._run_async(lambda: self._controller.solve_open_stack(), on_done=on_done)

    def _on_export_clicked(self) -> None:
        """Export button: a :class:`QFileDialog` save dialog (synchronous in
        Qt); the chosen path is written on a worker thread."""
        try:
            initial = self._controller.default_export_path(Path.cwd()).name
        except Exception:  # noqa: BLE001 - no stack open yet: generic name
            initial = "annotated-stack.png"
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Export annotated PNG",
            initial,
            "PNG image (*.png)",
        )
        if not path:
            return  # cancelled

        def on_done() -> None:
            snapshot = self._controller.snapshot
            if snapshot.error is not None:
                self._toast(f"Export failed: {snapshot.error}")
            elif snapshot.status is not None:
                self._toast(snapshot.status)

        self._run_async(
            lambda path=path: self._controller.export_annotated_png(path),
            on_done=on_done,
        )

    def _toast(self, title: str) -> None:
        if self._show_toast is not None:
            self._show_toast(title)

    def _run_async(self, fn: Any, *, on_done: Callable[[], None] | None = None) -> None:
        """Run ``fn`` on a daemon worker thread; the busy state is cleared on
        the main thread when it finishes (and ``on_done`` runs there, via
        ``invoke_on_main`` — a zero-timer WITH the QApplication as context
        object, so the callback lands on the Qt main thread even though this
        is called from the worker)."""
        if self._busy:
            return
        self._busy = True
        self._solve_button.setEnabled(False)
        self._export_button.setEnabled(False)

        def work() -> None:
            try:
                fn()
            except Exception:  # never propagate to the thread
                logger.exception("solve panel worker failed")
            finally:
                self._marshal(lambda: self._on_work_done(on_done))

        threading.Thread(target=work, name="seestar-qt-solve", daemon=True).start()

    def _on_work_done(self, on_done: Callable[[], None] | None = None) -> None:
        self._busy = False
        snapshot = self._controller.snapshot
        has_stack = snapshot.stack_frame_id is not None
        self._solve_button.setEnabled(has_stack and not snapshot.solving)
        self._export_button.setEnabled(has_stack)
        if on_done is not None:
            try:
                on_done()
            except Exception:
                logger.exception("solve panel on_done callback failed")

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
                logger.debug("solve panel callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: SolveSnapshot) -> None:
        """Controller listener: render on the main thread (notifications may
        come from a worker thread, so marshal through :meth:`_marshal`; on
        the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _on_destroyed(self, *_args: Any) -> None:
        """Teardown: stop observing the controller (the GTK original removed
        its listener on destroy)."""
        self._controller.remove_listener(self._on_snapshot)

    def _render(self, snapshot: SolveSnapshot) -> None:
        """Render a frozen snapshot: the stack label, the buttons' sensitivity,
        and the status."""
        self._stack_label.setText(snapshot.stack_label or "no stack open")
        has_stack = snapshot.stack_frame_id is not None
        if not self._busy:
            self._solve_button.setEnabled(has_stack and not snapshot.solving)
            self._export_button.setEnabled(has_stack)
        if snapshot.error is not None:
            self._status_label.setText(snapshot.error)
            self._status_label.setStyleSheet("color: #c01c28;")
            self._status_label.setProperty("error", True)
        else:
            self._status_label.setStyleSheet("color: #9a9996;")
            self._status_label.setProperty("error", False)
            if snapshot.status is not None:
                self._status_label.setText(snapshot.status)
            elif snapshot.solved is not None:
                self._status_label.setText(
                    f"solved ({snapshot.solved.solver}, {snapshot.solved.n_stars} stars)"
                )
            else:
                self._status_label.setText("")


class EnhancePage(QWidget):
    """The Enhance page: the :class:`EnhanceEditor` (frame list + sliders |
    before/after preview + persistence buttons) with the
    :class:`SolvePanel` below it (astrometry ticket 03 — Solve + Export
    annotated PNG of the stack open in the viewer) and the
    :class:`~seestar_controller.qt.gaia_overlay_view.CrossmatchOverlayView`
    below that (pyside6-migration ticket 08 — the cross-match overlay of the
    open stack).

    ``viewer_controller`` is the app's shared
    :class:`~seestar_controller.enhance.viewer_controller.ViewerController`
    and ``editor_controller`` the shared
    :class:`~seestar_controller.enhance.editor_controller.EditorController`,
    ``crossmatch_controller`` the shared
    :class:`~seestar_controller.gaia.overlay.CrossmatchController`, and
    ``solve_controller`` the shared
    :class:`~seestar_controller.astrometry.controller.SolveController` (the
    app window passes all four via
    :func:`seestar_controller.qt.views.build_view`); when omitted, the page
    creates its own following its viewer controller, so it also constructs
    standalone. ``show_toast`` is an optional ``show_toast(title)`` callable
    the solve panel reports its outcomes through (the window passes its
    toast presenter). The cross-match overlay panel (pyside6-migration ticket
    08) sits below the solve panel, driven by the shared cross-match
    controller.
    """

    #: The pure-layer view id of this page.
    view_id = "enhance"

    def __init__(
        self,
        viewer_controller: ViewerController | None = None,
        editor_controller: EditorController | None = None,
        crossmatch_controller: CrossmatchController | None = None,
        solve_controller: SolveController | None = None,
        *,
        show_toast: ShowToast | None = None,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._viewer_controller = (
            viewer_controller if viewer_controller is not None else ViewerController()
        )
        self._editor_controller = (
            editor_controller
            if editor_controller is not None
            else EditorController(
                self._viewer_controller, invoke_on_main=invoke_on_main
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
        self._solve_controller = (
            solve_controller
            if solve_controller is not None
            else SolveController(
                viewer_controller=self._viewer_controller,
                invoke_on_main=invoke_on_main,
            )
        )
        self._invoke_on_main = invoke_on_main or _direct_invoke

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._editor = EnhanceEditor(
            self._viewer_controller,
            self._editor_controller,
            invoke_on_main=self._invoke_on_main,
        )
        layout.addWidget(self._editor, stretch=1)
        self._solve_panel = SolvePanel(
            self._solve_controller,
            show_toast=show_toast,
            invoke_on_main=self._invoke_on_main,
        )
        layout.addWidget(self._solve_panel)
        # pyside6-migration ticket 08: the cross-match overlay panel below
        # the solve panel (the panel deferred from ticket 03)
        self._crossmatch_overlay = CrossmatchOverlayView(
            self._crossmatch_controller,
            invoke_on_main=self._invoke_on_main,
        )
        layout.addWidget(self._crossmatch_overlay)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def viewer_controller(self) -> ViewerController:
        """The shared pure-layer viewer controller backing this page."""
        return self._viewer_controller

    @property
    def editor_controller(self) -> EditorController:
        """The shared pure-layer editor controller driving this page."""
        return self._editor_controller

    @property
    def crossmatch_controller(self) -> CrossmatchController:
        """The shared cross-match controller driving the overlay panel."""
        return self._crossmatch_controller

    @property
    def crossmatch_overlay(self) -> CrossmatchOverlayView:
        """The cross-match overlay panel (pyside6-migration ticket 08 —
        radius / G-limit controls + Cross-match button + the annotated
        stack of the open stack)."""
        return self._crossmatch_overlay

    @property
    def solve_controller(self) -> SolveController:
        """The shared solve controller driving this page's solve panel."""
        return self._solve_controller

    @property
    def editor_widget(self) -> EnhanceEditor:
        """The enhance editor widget (stack list + sliders | before/after preview)."""
        return self._editor

    @property
    def solve_panel(self) -> SolvePanel:
        """The solve panel (Solve + Export annotated PNG of the open stack)."""
        return self._solve_panel

    @property
    def save_enhanced_button(self) -> QPushButton:
        """The editor's Save enhanced button (image-enhance ticket 04)."""
        return self._editor.save_enhanced_button

    @property
    def save_preset_button(self) -> QPushButton:
        """The editor's Save preset button (image-enhance ticket 04)."""
        return self._editor.save_preset_button

    @property
    def export_png_button(self) -> QPushButton:
        """The editor's Export PNG button (image-enhance ticket 04)."""
        return self._editor.export_png_button

    @property
    def export_jpeg_button(self) -> QPushButton:
        """The editor's Export JPEG button (image-enhance ticket 04)."""
        return self._editor.export_jpeg_button
