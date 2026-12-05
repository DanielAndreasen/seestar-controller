"""The star-picker widget — the PySide6 port of the GTK star picker
(the GTK :mod:`seestar_controller.photometry.star_picker` was removed in
pyside6-migration ticket 11; this module is the port, ticket 04).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.photometry.picking`) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- :class:`PickCanvas` — the port of the ``Gtk.Picture`` (CONTAIN fit) +
  transparent ``Gtk.DrawingArea`` overlay + ``Gtk.GestureClick`` +
  ``Gtk.EventControllerMotion`` stack: one custom :class:`QWidget` that
  paints the tone-mapped preview pixmap CONTAIN-fitted (aspect kept, centered)
  and, on top, every pick's aperture circle + dashed sky annulus + label
  (target green, comp blue, check amber — check-star-plot ticket 02);
  :meth:`~PickCanvas.mousePressEvent` translates the click's widget
  coordinates back to 0-based image pixels (undoing the CONTAIN scale/offset
  AND the preview-vs-FITS downscale) and calls back into the view, which
  calls :meth:`~seestar_controller.photometry.picking.PickController.pick_at`;
  :meth:`~PickCanvas.mouseMoveEvent` drives the hover sky-coord readout;
- the **left pane** — the project's **stacks** as a :class:`QListWidget`
  (selecting a row opens the stack via the viewer controller — the pick
  controller adopts the opened image automatically; the list defaults to the
  stacks, newest-first, with the subs/enhanced behind the **Show all
  frames** :class:`QCheckBox`), a **Refresh** :class:`QPushButton`, the
  **role selector** (:class:`QComboBox` — Target / Comp / Check), the
  **go-to entry** (issue 06: "RA/Dec or name" :class:`QLineEdit` + **Go**
  button — a sky coordinate is parsed by
  :func:`~seestar_controller.photometry.picking.parse_goto_target` and placed
  via :meth:`~seestar_controller.photometry.picking.PickController.add_at_sky`
  with the selected role; an object name is resolved through the injectable
  ``name_resolver`` on a worker thread — the SIMBAD lookup blocks on the
  network), the **aperture** :class:`QDoubleSpinBox`\\ s (radius + sky
  annulus inner/outer, bound to
  :meth:`~seestar_controller.photometry.picking.PickController.set_aperture_params`),
  the **picks list** with a **Remove selected** button, the **Save picks**
  button, and the **catalog comps** panel
  (:class:`~seestar_controller.qt.suggestions_panel.SuggestionsPanel`) — the
  whole left pane sits in a :class:`QScrollArea` so it scrolls instead of
  forcing the page/window minimum height up;
- the two panes sit in a :class:`QSplitter` (the Qt counterpart of the GTK
  ``Gtk.Paned``).

:class:`StarPickerView` is a thin observer over the pure
:class:`~seestar_controller.photometry.picking.PickController` and
:class:`~seestar_controller.enhance.viewer_controller.ViewerController`.
Listener notifications that arrive from a worker thread are marshalled onto
the Qt main thread through ``invoke_on_main`` — a zero-timer WITH the
``QApplication`` as context object (:func:`seestar_controller.qt.viewer.invoke_on_main`).

The widget re-renders on every frozen
:class:`~seestar_controller.photometry.picking.PickSession` and
:class:`~seestar_controller.enhance.viewer_controller.ViewerSnapshot`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.catalog.coords import J2000Coord
from seestar_controller.enhance.fits_io import EnhanceError, StackInfo
from seestar_controller.enhance.render import render_preview
from seestar_controller.enhance.viewer_controller import (
    ViewerController,
    ViewerSnapshot,
)
from seestar_controller.photometry.picking import (
    ROLE_CHECK,
    ROLE_COMP,
    ROLE_TARGET,
    GotoTarget,
    PickController,
    PickingError,
    PickSession,
    StarPickSpec,
    has_celestial_wcs,
    parse_goto_target,
    try_pixel_to_sky,
)
from seestar_controller.photometry.suggest import SuggestionController

from .suggestions_panel import SuggestionsPanel
from .viewer import invoke_on_main, qpixmap_from_pil, subtitle_rich

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: Left-pane width at construction (pixels; the user can drag the splitter).
LEFT_PANE_POSITION = 320

#: Minimum content height (pixels) of the left pane's scrolled window — the
#: left pane scrolls instead of forcing the page/window minimum height up.
LEFT_PANE_MIN_CONTENT_HEIGHT = 200

#: Role selector entries: display label -> store role (the check star is
#: designated here — check-star-plot ticket 02; at most one check pick, with
#: replace semantics like the target).
ROLE_CHOICES: tuple[tuple[str, str], ...] = (
    ("Target", ROLE_TARGET),
    ("Comp", ROLE_COMP),
    ("Check", ROLE_CHECK),
)

#: Aperture spin ranges: ``(lower, upper, step, digits)``.
RADIUS_RANGE = (0.5, 50.0, 0.5, 1)
SKY_IN_RANGE = (1.0, 100.0, 0.5, 1)
SKY_OUT_RANGE = (1.0, 200.0, 0.5, 1)

#: Overlay colors (hex): the target star is green, comps blue, the check star
#: amber (check-star-plot ticket 02).
TARGET_COLOR = "#4de673"
COMP_COLOR = "#73b3ff"
CHECK_COLOR = "#fab833"

#: One aperture mark in widget coordinates: ``(wx, wy, radius, sky_in, sky_out,
#: role, label)`` — all radii in widget pixels.
Mark = tuple[float, float, float, float, float, str, str]

#: The name resolver used when none is injected: SIMBAD via the catalog facade
#: (cached, offline-graceful). Returns the first candidate's
#: :class:`~seestar_controller.catalog.coords.J2000Coord`; raises on failure
#: (the widget wraps it into a clean status / :class:`PickingError`).
NameResolver = Callable[[str], Any]

#: Item-data roles carrying the entry identity on a stack-list row.
_ROLE_FRAME_ID = int(Qt.ItemDataRole.UserRole)
_ROLE_KEY = int(Qt.ItemDataRole.UserRole) + 1

#: Item-data role carrying the pick index on a picks-list row.
_ROLE_PICK_INDEX = int(Qt.ItemDataRole.UserRole)

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def default_name_resolver(name: str) -> J2000Coord:
    """Resolve an object ``name`` to a J2000 coord via SIMBAD (the catalog
    facade's :func:`~seestar_controller.catalog.facade.lookup_name` — cached,
    offline-graceful). Blocks on the network on a cache miss, so the widget
    runs it on a worker thread."""
    from seestar_controller.catalog.facade import lookup_name

    return lookup_name(name)[0].coord


class PickCanvas(QWidget):
    """The clickable preview: the tone-mapped pixmap CONTAIN-fitted into the
    widget plus the aperture-mark overlay.

    The view injects two callables: ``marks_provider(width, height)`` returns
    the current :data:`Mark` tuple for a widget size, and ``click_handler(wx,
    wy)`` / ``hover_handler(wx, wy)`` receive widget coordinates. Painting
    and the coordinate mapping both go through the same CONTAIN transform, so
    what is drawn is exactly where the clicks land.
    """

    def __init__(
        self,
        marks_provider: Callable[[int, int], tuple[Mark, ...]],
        click_handler: Callable[[float, float], None],
        hover_handler: Callable[[float, float], None],
        hover_leave_handler: Callable[[], None],
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._marks_provider = marks_provider
        self._click_handler = click_handler
        self._hover_handler = hover_handler
        self._hover_leave_handler = hover_leave_handler
        self._pixmap = QPixmap()
        self._preview_size: tuple[int, int] = (0, 0)
        self.setMinimumSize(320, 240)
        self.setMouseTracking(True)

    # -- public helpers (also used by the widget tests) --------------------------

    def set_pixmap(self, pixmap: QPixmap, preview_size: tuple[int, int]) -> None:
        """Show ``pixmap`` (a preview of ``preview_size`` pixels) and repaint."""
        self._pixmap = pixmap
        self._preview_size = preview_size
        self.update()

    def clear(self) -> None:
        """Remove the image."""
        self._pixmap = QPixmap()
        self._preview_size = (0, 0)
        self.update()

    def has_image(self) -> bool:
        """Whether a (non-null) pixmap is currently shown (test helper)."""
        return not self._pixmap.isNull()

    @property
    def pixmap(self) -> QPixmap:
        """The current preview pixmap (test helper)."""
        return self._pixmap

    @property
    def preview_size(self) -> tuple[int, int]:
        """The preview pixmap's size in pixels (test helper)."""
        return self._preview_size

    # -- painting + events ---------------------------------------------------------

    def paintEvent(self, event: Any) -> None:
        """Paint the CONTAIN-fitted preview + the aperture marks."""
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#202020"))
        if not self._pixmap.isNull():
            scale, ox, oy = _contain_transform(
                self._pixmap.width(), self._pixmap.height(), self.width(), self.height()
            )
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(
                int(ox), int(oy), int(self._pixmap.width() * scale), int(self._pixmap.height() * scale),
                self._pixmap,
            )
        for wx, wy, radius, sky_in, sky_out, role, label in self._marks_provider(
            self.width(), self.height()
        ):
            if role == ROLE_TARGET:
                color = TARGET_COLOR
            elif role == ROLE_CHECK:
                color = CHECK_COLOR
            else:
                color = COMP_COLOR
            pen = QPen(QColor(color))
            pen.setWidthF(1.5)
            painter.setPen(pen)
            painter.drawEllipse(
                int(wx - radius), int(wy - radius), int(2 * radius), int(2 * radius)
            )
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            for annulus in (sky_in, sky_out):
                painter.drawEllipse(
                    int(wx - annulus), int(wy - annulus),
                    int(2 * annulus), int(2 * annulus),
                )
            painter.setPen(QPen(QColor(color)))
            painter.drawText(int(wx + radius + 3), int(wy - radius - 3), label)
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Click on the preview: hand the widget coordinates to the view."""
        if event.button() == Qt.MouseButton.LeftButton:
            self._click_handler(float(event.position().x()), float(event.position().y()))
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Hover: hand the widget coordinates to the view (sky-coord readout)."""
        self._hover_handler(float(event.position().x()), float(event.position().y()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: Any) -> None:
        """The pointer left the canvas: clear the hover readout."""
        self._hover_leave_handler()
        super().leaveEvent(event)


def _contain_transform(
    pix_w: float, pix_h: float, width: float, height: float
) -> tuple[float, float, float]:
    """The CONTAIN fit of a ``pix_w`` x ``pix_h`` image into ``width`` x
    ``height``: returns ``(scale, ox, oy)`` so that preview pixel ``(px, py)``
    lands at widget ``(ox + px * scale, oy + py * scale)``."""
    if pix_w <= 0 or pix_h <= 0:
        return 1.0, 0.0, 0.0
    scale = min(width / pix_w, height / pix_h)
    ox = (width - pix_w * scale) / 2.0
    oy = (height - pix_h * scale) / 2.0
    return scale, ox, oy


class StarPickerView(QWidget):
    """The Photometry view's star picker: stack list + role/aperture controls
    + picks list + Save picks + catalog-comps panel on the left, the
    clickable preview with the aperture overlay on the right.

    Constructed with the shared controllers (the app passes them; fresh ones
    are created when omitted, so the widget also works standalone):
    ``picker_controller`` / ``viewer_controller`` and ``suggest_controller``
    (defaults to one bound to this view's pick controller). ``name_resolver``
    (issue 06) resolves the object names of the go-to entry; it defaults to
    :func:`default_name_resolver` (SIMBAD via the catalog facade) and is
    injectable so tests never touch the network. ``invoke_on_main`` marshals
    worker-thread notifications onto the Qt main thread (default:
    :func:`seestar_controller.qt.viewer.invoke_on_main` — a zero-timer WITH
    the ``QApplication`` as context object).
    """

    def __init__(
        self,
        picker_controller: PickController | None = None,
        viewer_controller: ViewerController | None = None,
        suggest_controller: SuggestionController | None = None,
        name_resolver: NameResolver | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if viewer_controller is None and picker_controller is not None:
            viewer_controller = picker_controller.viewer_controller
        if viewer_controller is None:
            viewer_controller = ViewerController()
        self._viewer_controller = viewer_controller
        if picker_controller is None:
            picker_controller = PickController(viewer_controller=viewer_controller)
        elif picker_controller.viewer_controller is None:
            picker_controller.attach_viewer(viewer_controller)
        self._picker_controller = picker_controller
        if suggest_controller is None:
            # default: follow this view's pick controller; the app passes the
            # shared one, configured with the settings radius
            suggest_controller = SuggestionController(
                picker_controller=picker_controller
            )
        self._suggest_controller = suggest_controller
        self._name_resolver: NameResolver = (
            name_resolver if name_resolver is not None else default_name_resolver
        )
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._goto_thread: threading.Thread | None = None
        self._stack_keys: tuple[str, ...] = ()
        self._rows: dict[str, QListWidgetItem] = {}
        self._updating = False  # guard against programmatic signal loops
        self._shown_image: Any = None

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

        self._picker_controller.add_listener(self._on_pick_session)
        self._viewer_controller.add_listener(self._on_viewer_snapshot)
        self._on_viewer_snapshot(self._viewer_controller.snapshot)
        self._on_pick_session(self._picker_controller.snapshot)

    # -- construction ------------------------------------------------------------

    def _build_left_pane(self) -> QWidget:
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)

        heading = QLabel("Stacks")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        left_layout.addWidget(heading)

        self._list = QListWidget()
        self._list.setMinimumWidth(260)
        self._list.setMinimumHeight(100)
        self._list.currentItemChanged.connect(self._on_current_changed)
        left_layout.addWidget(self._list, stretch=1)

        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip("Re-list the stacks of the current project")
        self._refresh_button.clicked.connect(self._on_refresh_clicked)
        self._show_all_button = QCheckBox("Show all frames")
        self._show_all_button.setToolTip(
            "Also list the subs and enhanced frames (default: stacks only, "
            "newest first — photometry is done on stacks)"
        )
        self._show_all_button.toggled.connect(self._on_show_all_toggled)
        controls = QHBoxLayout()
        controls.addWidget(self._refresh_button)
        controls.addWidget(self._show_all_button)
        controls.addStretch(1)
        left_layout.addLayout(controls)

        picking_group = QGroupBox("Picking")
        picking_form = QFormLayout(picking_group)
        self._role_dropdown = QComboBox()
        self._role_dropdown.addItems([label for label, _role in ROLE_CHOICES])
        self._role_dropdown.setToolTip(
            "Role of the next clicked star (Target / Comp / Check)"
        )
        picking_form.addRow("Role", self._role_dropdown)
        left_layout.addWidget(picking_group)

        # issue 06: "go to RA/Dec or name" — places the pick via
        # PickController.add_at_sky on the solved frame (no need to recognize
        # the target star visually)
        goto_group = QGroupBox("Go to target")
        goto_form = QFormLayout(goto_group)
        goto_row = QHBoxLayout()
        self._goto_entry = QLineEdit()
        self._goto_entry.setPlaceholderText("e.g. 5h32m00s +22d00m00s, or M 42")
        self._goto_entry.setToolTip(
            "Go to a sky coordinate (RA/Dec, comma or space separated) or an "
            "object name (resolved via SIMBAD); the pick is placed at the "
            "WCS pixel of the solved frame with the selected role"
        )
        self._goto_entry.returnPressed.connect(self._on_goto_clicked)
        self._goto_button = QPushButton("Go")
        self._goto_button.setToolTip(
            "Resolve the entry and place the pick at that sky position"
        )
        self._goto_button.clicked.connect(self._on_goto_clicked)
        goto_row.addWidget(self._goto_entry, stretch=1)
        goto_row.addWidget(self._goto_button)
        goto_form.addRow("RA/Dec or name", goto_row)
        left_layout.addWidget(goto_group)

        aperture_group = QGroupBox("Aperture (px)")
        aperture_form = QFormLayout(aperture_group)
        self._radius_spin = self._make_spin(RADIUS_RANGE, "Aperture radius")
        self._sky_in_spin = self._make_spin(SKY_IN_RANGE, "Sky annulus inner")
        self._sky_out_spin = self._make_spin(SKY_OUT_RANGE, "Sky annulus outer")
        for spin, title in (
            (self._radius_spin, "Radius"),
            (self._sky_in_spin, "Sky inner"),
            (self._sky_out_spin, "Sky outer"),
        ):
            aperture_form.addRow(title, spin)
        left_layout.addWidget(aperture_group)

        picks_heading = QLabel("Picks")
        picks_heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        left_layout.addWidget(picks_heading)

        self._picks_list = QListWidget()
        self._picks_list.setMinimumWidth(260)
        self._picks_list.setMinimumHeight(80)
        left_layout.addWidget(self._picks_list, stretch=1)

        self._remove_button = QPushButton("Remove selected")
        self._remove_button.setToolTip("Remove the selected pick from the session")
        self._remove_button.clicked.connect(self._on_remove_clicked)
        left_layout.addWidget(self._remove_button)

        self._save_button = QPushButton("Save picks")
        self._save_button.setToolTip(
            "Save the picks (target + comps + check) into the current project"
        )
        self._save_button.clicked.connect(self._on_save_clicked)
        left_layout.addWidget(self._save_button)

        self._suggestions_panel = SuggestionsPanel(
            self._suggest_controller, invoke_on_main=self._invoke_on_main
        )
        left_layout.addWidget(self._suggestions_panel)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        left_layout.addWidget(self._status_label)

        # The left pane scrolls vertically instead of demanding its full
        # natural height: the scrolled window's minimum is small, so the
        # Photometry page — and therefore the window — keeps a small minimum
        # size; every control stays reachable via the scrollbar.
        scrolled = QScrollArea()
        scrolled.setWidgetResizable(True)
        scrolled.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scrolled.setMinimumHeight(LEFT_PANE_MIN_CONTENT_HEIGHT)
        scrolled.setWidget(left)
        return scrolled

    def _make_spin(
        self, range_: tuple[float, float, float, int], tooltip: str
    ) -> QDoubleSpinBox:
        lower, upper, step, digits = range_
        spin = QDoubleSpinBox()
        spin.setRange(lower, upper)
        spin.setSingleStep(step)
        spin.setDecimals(digits)
        spin.setValue(lower)
        spin.setToolTip(tooltip)
        spin.valueChanged.connect(self._on_aperture_changed)
        return spin

    def _build_right_pane(self) -> QWidget:
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)

        self._canvas = PickCanvas(
            marks_provider=self._compute_marks,
            click_handler=self._on_canvas_clicked,
            hover_handler=self._on_canvas_hover,
            hover_leave_handler=self._on_canvas_hover_leave,
        )
        self._placeholder = QLabel("no stack open")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("color: #9a9996; font-size: 16px;")
        self._preview_stack = QStackedWidget()
        self._preview_stack.addWidget(self._placeholder)  # index 0
        self._preview_stack.addWidget(self._canvas)  # index 1
        self._preview_stack.setCurrentIndex(0)
        self._preview_stack.setFrameShape(QStackedWidget.Shape.StyledPanel)
        right_layout.addWidget(self._preview_stack, stretch=1)

        # issue 06: the hover sky-coord readout (caption under the preview)
        self._hover_label = QLabel("")
        self._hover_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._hover_label.setStyleSheet("color: #9a9996; font-size: 11px;")
        right_layout.addWidget(self._hover_label)
        self._info_label = QLabel("")
        self._info_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._info_label.setStyleSheet("color: #9a9996; font-size: 11px;")
        right_layout.addWidget(self._info_label)
        return right

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> PickController:
        """The pure-layer pick controller backing this widget."""
        return self._picker_controller

    @property
    def picker_controller(self) -> PickController:
        """Alias of :attr:`controller`."""
        return self._picker_controller

    @property
    def viewer_controller(self) -> ViewerController:
        """The pure-layer viewer controller (stack list) backing this widget."""
        return self._viewer_controller

    @property
    def suggest_controller(self) -> SuggestionController:
        """The pure-layer catalog-assist controller backing the suggestions panel."""
        return self._suggest_controller

    @property
    def suggestions_panel(self) -> SuggestionsPanel:
        """The catalog-comps suggestions panel in the left pane."""
        return self._suggestions_panel

    @property
    def splitter(self) -> QSplitter:
        return self._splitter

    @property
    def list_widget(self) -> QListWidget:
        """The stack list."""
        return self._list

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button (re-lists the stacks)."""
        return self._refresh_button

    @property
    def show_all_button(self) -> QCheckBox:
        """The 'Show all frames' check box (the list filter toggle)."""
        return self._show_all_button

    @property
    def picks_list(self) -> QListWidget:
        """The picks list."""
        return self._picks_list

    @property
    def role_dropdown(self) -> QComboBox:
        """The role selector (Target / Comp / Check)."""
        return self._role_dropdown

    @property
    def radius_spin(self) -> QDoubleSpinBox:
        """The aperture-radius spin."""
        return self._radius_spin

    @property
    def sky_in_spin(self) -> QDoubleSpinBox:
        """The sky-annulus-inner spin."""
        return self._sky_in_spin

    @property
    def sky_out_spin(self) -> QDoubleSpinBox:
        """The sky-annulus-outer spin."""
        return self._sky_out_spin

    @property
    def remove_button(self) -> QPushButton:
        """The Remove selected button."""
        return self._remove_button

    @property
    def save_button(self) -> QPushButton:
        """The Save picks button."""
        return self._save_button

    @property
    def goto_entry(self) -> QLineEdit:
        """The "go to RA/Dec or name" entry (issue 06)."""
        return self._goto_entry

    @property
    def goto_button(self) -> QPushButton:
        """The go-to button next to the entry (issue 06)."""
        return self._goto_button

    @property
    def hover_label(self) -> QLabel:
        """The hover sky-coord readout under the preview (issue 06)."""
        return self._hover_label

    @property
    def info_label(self) -> QLabel:
        """The info label under the preview."""
        return self._info_label

    @property
    def status_label(self) -> QLabel:
        """The status label (left pane)."""
        return self._status_label

    @property
    def canvas(self) -> PickCanvas:
        """The preview canvas (right pane)."""
        return self._canvas

    @property
    def preview_stack(self) -> QStackedWidget:
        """The preview stack (placeholder page / canvas page)."""
        return self._preview_stack

    @property
    def placeholder(self) -> QLabel:
        """The placeholder page label (right pane)."""
        return self._placeholder

    @property
    def name_resolver(self) -> NameResolver:
        """The object-name resolver of the go-to entry (issue 06)."""
        return self._name_resolver

    def pick_marks(self) -> tuple[Mark, ...]:
        """The current aperture marks in widget coordinates (one per pick)."""
        return self._compute_marks(self._canvas.width(), self._canvas.height())

    def row_count(self) -> int:
        """The number of stack rows currently shown (test helper)."""
        return len(self._rows)

    def row_label(self, index: int) -> str:
        """The label line of the stack row at ``index`` (test helper)."""
        widget = self._list.itemWidget(self._list.item(index)) if self._list.item(index) else None
        if widget is None:
            return ""
        layout = widget.layout()
        item = layout.itemAt(0) if layout is not None else None
        child = item.widget() if item is not None else None
        return child.text() if isinstance(child, QLabel) else ""

    def row_subtitle(self, index: int) -> str:
        """The subtitle line of the stack row at ``index`` (test helper)."""
        widget = self._list.itemWidget(self._list.item(index)) if self._list.item(index) else None
        if widget is None:
            return ""
        layout = widget.layout()
        item = layout.itemAt(1) if layout is not None and layout.count() > 1 else None
        child = item.widget() if item is not None else None
        return child.text() if isinstance(child, QLabel) else ""

    # -- coordinate mapping (CONTAIN fit + preview downscale) ------------------------

    def _allocation_size(self) -> tuple[int, int]:
        """The canvas' current size (falls back to the preview size before the
        widget is realized)."""
        width = self._canvas.width()
        height = self._canvas.height()
        pw, ph = self._canvas.preview_size
        if width <= 0:
            width = pw or 1
        if height <= 0:
            height = ph or 1
        return width, height

    def _contain_transform(self, width: int, height: int) -> tuple[float, float, float]:
        """The CONTAIN fit of the preview into ``width`` x ``height``:
        returns ``(scale, ox, oy)`` so that preview pixel ``(px, py)`` lands
        at widget ``(ox + px * scale, oy + py * scale)``."""
        pw, ph = self._canvas.preview_size
        return _contain_transform(pw, ph, width, height)

    def widget_to_image(self, wx: float, wy: float) -> tuple[float, float]:
        """Widget coordinates (canvas space) -> 0-based FITS image pixel
        ``(x, y)`` (undoing the CONTAIN scale/offset and the
        preview-vs-FITS downscale)."""
        image = self._picker_controller.image
        pw, ph = self._canvas.preview_size
        if image is None or pw <= 0 or ph <= 0:
            return wx, wy
        width, height = self._allocation_size()
        scale, ox, oy = self._contain_transform(width, height)
        if scale <= 0.0:
            return wx, wy
        x = (wx - ox) / scale * (image.width / pw)
        y = (wy - oy) / scale * (image.height / ph)
        return x, y

    def image_to_widget(self, x: float, y: float) -> tuple[float, float]:
        """The inverse of :meth:`widget_to_image`: 0-based FITS image pixel
        -> widget coordinates."""
        image = self._picker_controller.image
        pw, ph = self._canvas.preview_size
        if image is None or pw <= 0 or ph <= 0:
            return x, y
        width, height = self._allocation_size()
        scale, ox, oy = self._contain_transform(width, height)
        px = x / image.width * pw
        py = y / image.height * ph
        return ox + px * scale, oy + py * scale

    # -- go to RA/Dec or name (issue 06) ----------------------------------------------

    def _selected_role(self) -> str:
        """The role currently selected in the role dropdown."""
        selected = self._role_dropdown.currentIndex()
        return ROLE_CHOICES[selected][1] if 0 <= selected < len(ROLE_CHOICES) else ROLE_COMP

    def _resolve_name(self, name: str) -> J2000Coord:
        """Resolve ``name`` through :attr:`name_resolver` into a
        :class:`J2000Coord`; any resolver failure becomes a clean
        :class:`PickingError`."""
        try:
            resolved = self._name_resolver(name)
        except Exception as exc:  # any resolver failure becomes a clean error
            raise PickingError(f"cannot resolve {name!r}: {exc}") from exc
        ra = getattr(resolved, "ra_deg", None)
        dec = getattr(resolved, "dec_deg", None)
        if (ra is None or dec is None) and isinstance(resolved, (tuple, list)) and len(resolved) == 2:
            ra, dec = resolved[0], resolved[1]
        if ra is None or dec is None:
            raise PickingError(
                f"name resolver returned {resolved!r} for {name!r} — not a sky coord"
            )
        try:
            return J2000Coord(ra_deg=float(ra), dec_deg=float(dec))
        except (TypeError, ValueError) as exc:
            raise PickingError(
                f"name resolver returned {resolved!r} for {name!r} — not a sky coord: {exc}"
            ) from exc

    def go_to(self, text: str) -> StarPickSpec:
        """Synchronously go to a sky coordinate or object name (issue 06):
        parse ``text`` (see
        :func:`~seestar_controller.photometry.picking.parse_goto_target`),
        resolve a name through :attr:`name_resolver`, and place the pick with
        the selected role via
        :meth:`~seestar_controller.photometry.picking.PickController.add_at_sky`
        on the current (solved) frame.

        Returns the new :class:`StarPickSpec` (a name entry is used as the
        pick's label). Raises :class:`PickingError` with a clean message on a
        malformed entry, an unresolvable name, no image, no WCS, or a position
        mapping outside the frame.
        """
        target: GotoTarget = parse_goto_target(text)
        if target.kind == "coords":
            coord = target.coord
            assert coord is not None
            label: str | None = None
        else:
            coord = self._resolve_name(target.name)
            label = target.name
        role = self._selected_role()
        return self._picker_controller.add_at_sky(
            coord, role, label=label or self._next_label(role)
        )

    def _on_goto_clicked(self) -> None:
        """Go button / Enter in the go-to entry: a coordinate is placed
        directly; a name is resolved on a worker thread (the SIMBAD lookup
        blocks on the network) and placed on the main thread when done."""
        text = self._goto_entry.text()
        try:
            target = parse_goto_target(text)
        except PickingError as exc:
            self.set_status(str(exc), error=True)
            return
        if target.kind == "coords":
            self._apply_goto(target.coord, label=None)
            return
        if self._goto_thread is not None and self._goto_thread.is_alive():
            return  # a resolve is already running
        self.set_status(f"resolving {target.name!r}…", error=False)
        thread = threading.Thread(
            target=self._resolve_worker,
            args=(target.name,),
            name="photometry-goto-resolve",
            daemon=True,
        )
        self._goto_thread = thread
        thread.start()

    def _resolve_worker(self, name: str) -> None:
        """Worker thread: resolve ``name`` (blocks on the network on a cache
        miss), then marshal the result back to the Qt main thread (through
        :meth:`_marshal` — a zero-timer WITH the ``QApplication`` as context
        object, guarded against a destroyed widget)."""
        try:
            coord = self._resolve_name(name)
        except PickingError as exc:
            message = str(exc)  # capture: the except variable is deleted after the block
            self._marshal(lambda: self._on_goto_resolved(name, None, message))
            return
        self._marshal(lambda: self._on_goto_resolved(name, coord, None))

    def _on_goto_resolved(
        self, name: str, coord: J2000Coord | None, error: str | None
    ) -> None:
        """Main-thread callback of the name resolve."""
        if error is not None or coord is None:
            self.set_status(f"cannot resolve {name!r}: {error}", error=True)
        else:
            self._apply_goto(coord, label=name)

    def _apply_goto(self, coord: J2000Coord | None, *, label: str | None) -> StarPickSpec | None:
        """Place the pick at ``coord`` with the selected role via
        ``add_at_sky``; a failure is a clean error status. Returns the spec
        (None on failure)."""
        if coord is None:
            return None
        role = self._selected_role()
        try:
            spec = self._picker_controller.add_at_sky(
                coord, role, label=label or self._next_label(role)
            )
        except PickingError as exc:
            self.set_status(str(exc), error=True)
            return None
        self.set_status(f"went to {spec.describe()}", error=False)
        return spec

    # -- hover sky-coord readout (issue 06) --------------------------------------------

    def sky_at_widget(self, wx: float, wy: float) -> J2000Coord | None:
        """The sky coord of the hovered widget position ``(wx, wy)`` (mapped
        through the same CONTAIN transform as the clicks); None when no image
        is open or the frame has no usable WCS."""
        image = self._picker_controller.image
        if image is None:
            return None
        x, y = self.widget_to_image(wx, wy)
        return try_pixel_to_sky(image.header, x, y)

    def hover_text(self, wx: float, wy: float) -> str:
        """The hover readout text for the widget position ``(wx, wy)``:
        RA/Dec + pixel when the frame has a WCS, pixel-only otherwise."""
        image = self._picker_controller.image
        if image is None:
            return ""
        x, y = self.widget_to_image(wx, wy)
        coord = try_pixel_to_sky(image.header, x, y)
        if coord is None:
            return f"px {x:.1f}, {y:.1f} — no WCS on this frame"
        return (
            f"RA {coord.ra_hours:.5f}h  Dec {coord.dec_deg:+.5f}°"
            f"  —  px {x:.1f}, {y:.1f}"
        )

    def _on_canvas_hover(self, wx: float, wy: float) -> None:
        self._hover_label.setText(self.hover_text(wx, wy))

    def _on_canvas_hover_leave(self) -> None:
        self._hover_label.setText("")

    # -- aperture marks + canvas events -------------------------------------------------

    def _compute_marks(self, width: int, height: int) -> tuple[Mark, ...]:
        """Compute the aperture marks of the current picks in widget
        coordinates for a ``width`` x ``height`` canvas: one
        ``(wx, wy, radius, sky_in, sky_out, role, label)`` per pick (radii in
        widget pixels)."""
        image = self._picker_controller.image
        pw, ph = self._canvas.preview_size
        if image is None or pw <= 0 or ph <= 0:
            return ()
        scale, ox, oy = self._contain_transform(width, height)
        aperture = self._picker_controller.aperture
        # widget pixels per FITS pixel (x and y may differ when the preview
        # is not square-proportional — average for the radii)
        per_x = pw / image.width * scale
        per_y = ph / image.height * scale
        per_px = (per_x + per_y) / 2.0
        marks: list[Mark] = []
        for pick in self._picker_controller.picks:
            px = pick.x / image.width * pw
            py = pick.y / image.height * ph
            wx = ox + px * scale
            wy = oy + py * scale
            marks.append(
                (
                    wx,
                    wy,
                    aperture.radius_px * per_px,
                    aperture.sky_in_px * per_px,
                    aperture.sky_out_px * per_px,
                    pick.role,
                    pick.label or pick.role,
                )
            )
        return tuple(marks)

    def _on_canvas_clicked(self, wx: float, wy: float) -> None:
        """Click on the preview: translate widget coords -> image pixel and
        pick with the selected role."""
        if self._updating:
            return
        role = self._selected_role()
        x, y = self.widget_to_image(wx, wy)
        try:
            spec = self._picker_controller.pick_at(x, y, role, label=self._next_label(role))
        except PickingError as exc:
            self.set_status(str(exc), error=True)
            return
        if spec.coord is None:
            # pixel-only pick: the frame has no usable WCS (e.g. a raw Seestar
            # sub) — the pick works in pixel space, sky coords need a
            # plate-solved frame
            self.set_status(
                f"picked {spec.describe()} — pixel-only (no WCS on this frame; "
                "plate-solve it for sky coords)",
                error=False,
            )
        else:
            self.set_status(f"picked {spec.describe()}", error=False)

    # -- controller listeners ------------------------------------------------------------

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
                logger.debug("star picker callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_pick_session(self, snapshot: PickSession) -> None:
        """Pick-controller listener: re-render the preview, the picks list,
        the aperture spins and the info label (marshalled onto the main thread
        when called from a worker)."""
        self._marshal(lambda: self._render_pick_session(snapshot))

    def _render_pick_session(self, snapshot: PickSession) -> None:
        image = snapshot.image
        if image is not None and image is not self._shown_image:
            self._shown_image = image
            self._show_image(image)
        self._preview_stack.setCurrentWidget(
            self._canvas if image is not None else self._placeholder
        )
        self._rebuild_pick_rows(snapshot.picks)
        self._updating = True
        try:
            aperture = snapshot.aperture
            self._radius_spin.setValue(aperture.radius_px)
            self._sky_in_spin.setValue(aperture.sky_in_px)
            self._sky_out_spin.setValue(aperture.sky_out_px)
        finally:
            self._updating = False
        self._canvas.update()
        self._update_info(snapshot)

    def _on_viewer_snapshot(self, snapshot: ViewerSnapshot) -> None:
        """Viewer listener: re-render the stack list + selection + status
        (marshalled onto the main thread when called from a worker)."""
        self._marshal(lambda: self._render_viewer(snapshot))

    def _render_viewer(self, snapshot: ViewerSnapshot) -> None:
        keys = tuple(s.key for s in snapshot.stacks)
        if keys != self._stack_keys:
            self._stack_keys = keys
            self._rebuild_rows(snapshot.stacks)
        self._updating = True
        try:
            # keep the toggle in sync with the controller's filter
            if self._show_all_button.isChecked() != snapshot.show_all:
                self._show_all_button.setChecked(snapshot.show_all)
            if snapshot.current is not None and snapshot.current.key in self._rows:
                row = self._rows[snapshot.current.key]
                if self._list.currentItem() is not row:
                    self._list.setCurrentItem(row)
        finally:
            self._updating = False
        if snapshot.error:
            self.set_status(snapshot.error, error=True)

    def _show_image(self, image: Any) -> None:
        """Render the tone-mapped preview of ``image`` into the canvas."""
        try:
            preview = render_preview(image)
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)
            return
        self._canvas.set_pixmap(qpixmap_from_pil(preview), preview.size)

    def _update_info(self, snapshot: PickSession) -> None:
        image = snapshot.image
        if image is None:
            self._info_label.setText("no stack open — pick a stack on the left")
            return
        target = next((p for p in snapshot.picks if p.role == ROLE_TARGET), None)
        check = next((p for p in snapshot.picks if p.role == ROLE_CHECK), None)
        comps = sum(1 for p in snapshot.picks if p.role == ROLE_COMP)
        wcs_note = "" if has_celestial_wcs(image.header) else " — no WCS (pixel-only picks)"
        self._info_label.setText(
            f"{image.width}x{image.height}{wcs_note} — {len(snapshot.picks)} pick(s): "
            f"target {'set' if target is not None else '—'}, "
            f"check {'set' if check is not None else '—'}, {comps} comp(s)"
        )

    # -- signals ---------------------------------------------------------------------------

    def _next_label(self, role: str) -> str:
        """The automatic label for the next pick: ``"Target"`` / ``"Check"`` /
        ``"Comp A"``, ``"Comp B"``, ..."""
        if role == ROLE_TARGET:
            return "Target"
        if role == ROLE_CHECK:
            return "Check"
        n = len(self._picker_controller.comps)
        letter = chr(ord("A") + min(n, 25))
        return f"Comp {letter}"

    def _on_current_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        """A stack row was selected -> open that stack (inline error on failure)."""
        if current is None or self._updating:
            return
        frame_id = current.data(_ROLE_FRAME_ID)
        if frame_id is None:
            return
        try:
            self._viewer_controller.open_stack(frame_id)
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)

    def _on_refresh_clicked(self) -> None:
        """Refresh: re-list the stacks (inline error on failure)."""
        try:
            self._viewer_controller.refresh_stacks()
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)

    def _on_show_all_toggled(self, checked: bool) -> None:
        """'Show all frames' toggled: switch the controller's list filter
        (stacks by default — photometry is done on stacks; all stored frames
        when on)."""
        if self._updating:
            return
        self._viewer_controller.set_show_all(checked)

    def _on_aperture_changed(self, _value: float) -> None:
        if self._updating:
            return
        try:
            self._picker_controller.set_aperture_params(
                radius_px=self._radius_spin.value(),
                sky_in_px=self._sky_in_spin.value(),
                sky_out_px=self._sky_out_spin.value(),
            )
        except PickingError as exc:
            self.set_status(str(exc), error=True)

    def _on_remove_clicked(self) -> None:
        index = self._picks_list.currentRow()
        if index < 0:
            return
        try:
            removed = self._picker_controller.remove_pick(index)
        except PickingError as exc:
            self.set_status(str(exc), error=True)
            return
        self.set_status(f"removed {removed.describe()}", error=False)

    def _on_save_clicked(self) -> None:
        try:
            saved = self._picker_controller.save()
        except PickingError as exc:
            self.set_status(str(exc), error=True)
            return
        self.set_status(f"saved {len(saved)} pick(s) into the project", error=False)

    # -- list rows + status ------------------------------------------------------------------

    def _rebuild_rows(self, stacks: tuple[StackInfo, ...]) -> None:
        """Rebuild the stack list rows from ``stacks`` (the subtitle carries
        the entry kind, bolded at the front so it scans)."""
        self._rows = {}
        self._list.clear()
        for stack in stacks:
            row_widget = QWidget()
            row_layout = QVBoxLayout(row_widget)
            row_layout.setContentsMargins(8, 6, 8, 6)
            row_layout.setSpacing(2)
            row_layout.addWidget(QLabel(stack.label()))
            subtitle = QLabel(subtitle_rich(stack))
            subtitle.setStyleSheet("color: #9a9996; font-size: 11px;")
            row_layout.addWidget(subtitle)
            item = QListWidgetItem()
            item.setData(_ROLE_KEY, stack.key)
            item.setData(_ROLE_FRAME_ID, stack.frame_id)
            item.setSizeHint(QSize(260, 46))
            self._list.addItem(item)
            self._list.setItemWidget(item, row_widget)
            self._rows[stack.key] = item

    def _rebuild_pick_rows(self, picks: tuple[StarPickSpec, ...]) -> None:
        """Rebuild the picks list rows from ``picks``."""
        self._picks_list.clear()
        for index, spec in enumerate(picks):
            item = QListWidgetItem(spec.describe())
            item.setData(_ROLE_PICK_INDEX, index)
            self._picks_list.addItem(item)

    def set_status(self, text: str, *, error: bool) -> None:
        """Set the status label (error styling when ``error``)."""
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)
