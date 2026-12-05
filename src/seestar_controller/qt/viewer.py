"""The Enhance-view image viewer widget — the PySide6 port of
:mod:`seestar_controller.enhance.viewer` (pyside6-migration ticket 03).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.enhance.fits_io` / :mod:`.render` /
:mod:`.viewer_controller`) or eagerly by the package ``__init__`` — the pure
layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- :class:`ImageCanvas` — the port of ``Gtk.Picture`` (``content_fit=CONTAIN``)
  **plus real zoom/pan**: a :class:`QGraphicsView` over a
  :class:`QGraphicsScene` holding one :class:`QGraphicsPixmapItem`; the mouse
  wheel zooms around the cursor (clamped), dragging pans
  (``ScrollHandDrag``), and the image is fitted to the viewport (CONTAIN)
  whenever it is set or the view resizes;
- :class:`EntryListWidget` — the port of the left pane's ``Gtk.ListBox`` +
  Refresh + "Show all frames" + status label: a :class:`QListWidget` with one
  row widget per
  :class:`~seestar_controller.enhance.fits_io.StackInfo` (label + subtitle,
  the entry ``kind`` bolded at the front of the subtitle as rich text — the
  Qt counterpart of the Pango markup), a **Refresh** :class:`QPushButton`, a
  **Show all frames** :class:`QCheckBox`, and an inline status
  :class:`QLabel`;
- :class:`ImageViewer` — the port of :class:`~seestar_controller.enhance.viewer.ImageViewer`:
  the entry list on the left, the tone-mapped preview on the
  :class:`ImageCanvas` (over a placeholder page of a :class:`QStackedWidget`)
  plus an info label on the right, in a :class:`QSplitter` (the Qt
  counterpart of the GTK ``Gtk.Paned``). PIL previews go through
  :func:`qimage_from_pil` / :func:`qpixmap_from_pil` (PIL -> ``QImage`` ->
  ``QPixmap`` — the Qt counterpart of the GTK ``Gdk.Texture.new_from_bytes``
  pattern).

:class:`ImageViewer` is a thin observer over the pure
:class:`~seestar_controller.enhance.viewer_controller.ViewerController` (the
app owns one shared instance; the window passes it down via
:func:`seestar_controller.qt.views.build_view`). Listener notifications that
arrive from a worker thread are marshalled onto the Qt main thread through
:func:`invoke_on_main` — a zero-timer WITH the ``QApplication`` as context
object (a context-less timer created in a thread without an event loop never
fires), the same pattern as :func:`seestar_controller.qt.app.invoke_on_main`.
"""

from __future__ import annotations

import html
import logging
import threading
from collections.abc import Callable
from typing import Any

from PIL import Image
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.enhance.fits_io import EnhanceError, StackInfo
from seestar_controller.enhance.viewer_controller import (
    ViewerController,
    ViewerSnapshot,
)

logger = logging.getLogger(__name__)

#: Left-pane width at construction (pixels; the user can drag the splitter).
LEFT_PANE_POSITION = 360

#: Zoom step per mouse-wheel notch.
ZOOM_STEP = 1.25

#: Zoom clamp (factor relative to the fitted view).
MIN_ZOOM = 0.02
MAX_ZOOM = 64.0

#: Item-data roles carrying the entry identity on a list row.
_ROLE_KEY = int(Qt.ItemDataRole.UserRole)
_ROLE_FRAME_ID = int(Qt.ItemDataRole.UserRole) + 1
_ROLE_PATH = int(Qt.ItemDataRole.UserRole) + 2

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


def invoke_on_main(callback: Callable[[], None]) -> None:
    """Marshal a pure-layer callback onto the Qt main thread.

    Mirrors :func:`seestar_controller.qt.app.invoke_on_main` — duplicated
    here (instead of imported) because ``qt.app`` imports ``qt.views`` which
    imports this module, so importing it back would be circular.

    The zero-timer MUST carry a context object: the pure controllers call
    this from worker threads, and a timer created without a context in a
    thread that has no event loop never fires. Passing the ``QApplication``
    (which lives in the main thread) makes Qt queue the timeout onto the
    main thread's event loop no matter which thread calls this. When no
    QApplication exists (pure unit tests with fakes), fall back to a direct
    call.
    """
    app = QApplication.instance()
    if app is not None:
        QTimer.singleShot(0, app, callback)
    else:
        callback()


def _direct_invoke(callback: Callable[[], None]) -> None:
    callback()


def subtitle_rich(stack: StackInfo) -> str:
    """The row subtitle as rich text with the entry ``kind`` BOLD at the
    front — the Qt counterpart of the GTK ``subtitle_markup``:
    ``<b>stack</b> · session … · jd …`` (image-enhance issue 05)."""
    subtitle = stack.subtitle()
    kind = stack.kind
    rest = subtitle[len(kind) :] if subtitle.startswith(kind) else f" {subtitle}"
    return f"<b>{html.escape(kind)}</b>{html.escape(rest)}"


def qimage_from_pil(image: Image.Image) -> QImage:
    """Build a :class:`QImage` from a PIL image (the Qt counterpart of the
    GTK ``texture_from_pil``: PIL -> raw bytes -> ``QImage``, copied so it
    is detached from the source buffer)."""
    img = image
    if img.mode not in ("L", "RGB", "RGBA"):
        img = img.convert("RGBA")
    if img.mode == "L":
        img = img.convert("RGB")
    width, height = img.size
    if img.mode == "RGB":
        data = img.tobytes("raw", "RGB")
        qimage = QImage(
            data, width, height, width * 3, QImage.Format.Format_RGB888
        )
    else:
        data = img.tobytes("raw", "RGBA")
        qimage = QImage(
            data, width, height, width * 4, QImage.Format.Format_RGBA8888
        )
    return qimage.copy()  # detach from the PIL buffer


def qpixmap_from_pil(image: Image.Image) -> QPixmap:
    """Build a :class:`QPixmap` from a PIL image (via :func:`qimage_from_pil`)."""
    return QPixmap.fromImage(qimage_from_pil(image))


class ImageCanvas(QGraphicsView):
    """The FITS image display: a zoom/pan canvas over one pixmap.

    - the mouse wheel zooms around the cursor (:data:`ZOOM_STEP` per notch,
      clamped to :data:`MIN_ZOOM` … :data:`MAX_ZOOM`);
    - dragging pans (``ScrollHandDrag``);
    - :meth:`set_pixmap` fits the image to the viewport (CONTAIN) and
      :meth:`reset_zoom` re-fits; resizing re-fits too.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self._item = QGraphicsPixmapItem()
        self._item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._scene.addItem(self._item)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setBackgroundBrush(QColor("#202020"))
        self.setMinimumSize(320, 240)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

    # -- public helpers (also used by the widget tests) --------------------------

    def set_pixmap(self, pixmap: QPixmap) -> None:
        """Show ``pixmap``, fitted to the viewport (CONTAIN)."""
        self._item.setPixmap(pixmap)
        self.reset_zoom()

    def clear(self) -> None:
        """Remove the image (the placeholder takes over)."""
        self._item.setPixmap(QPixmap())

    def has_image(self) -> bool:
        """Whether a (non-null) pixmap is currently shown (test helper)."""
        return not self._item.pixmap().isNull()

    @property
    def pixmap_item(self) -> QGraphicsPixmapItem:
        """The pixmap item (test helper)."""
        return self._item

    @property
    def zoom(self) -> float:
        """The current zoom factor relative to the fitted view."""
        return float(self.transform().m11())

    def reset_zoom(self) -> None:
        """Fit the image to the viewport (aspect ratio kept)."""
        if self._item.pixmap().isNull():
            return
        self.resetTransform()
        self.fitInView(self._item, Qt.AspectRatioMode.KeepAspectRatio)

    # -- zoom / pan ---------------------------------------------------------------

    def wheelEvent(self, event: QWheelEvent) -> None:
        """Mouse wheel: zoom in/out around the cursor."""
        if self._item.pixmap().isNull():
            super().wheelEvent(event)
            return
        steps = event.angleDelta().y() / 120.0
        if steps == 0:
            super().wheelEvent(event)
            return
        factor = ZOOM_STEP ** steps
        new_zoom = self.zoom * factor
        if not (MIN_ZOOM <= new_zoom <= MAX_ZOOM):
            return  # clamped — ignore the event
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.scale(factor, factor)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)

    def resizeEvent(self, event: Any) -> None:
        """Re-fit (CONTAIN) on resize while an image is shown."""
        super().resizeEvent(event)
        if not self._item.pixmap().isNull():
            self.reset_zoom()


class EntryListWidget(QWidget):
    """The left-pane frame list: heading + entry rows + Refresh + "Show all
    frames" + inline status — the Qt port of the GTK ``Gtk.ListBox`` pane.

    One row per :class:`~seestar_controller.enhance.fits_io.StackInfo`
    (label + subtitle with the kind bolded); selecting a row opens the entry
    via the controller (:meth:`~seestar_controller.enhance.viewer_controller.ViewerController.open_stack`
    for a stored frame, :meth:`~...ViewerController.open_path` for a
    file-based entry such as a mosaic); **Refresh** re-lists; **Show all
    frames** toggles the controller's list filter. The parent view registers
    as the controller listener and calls :meth:`render` with each snapshot.
    """

    def __init__(
        self,
        controller: ViewerController,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._keys: tuple[str, ...] = ()
        self._rows: dict[str, QListWidgetItem] = {}
        self._updating = False  # guard against programmatic selection loops

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        heading = QLabel("Frames")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        layout.addWidget(heading)

        self._list = QListWidget()
        self._list.setMinimumWidth(280)
        self._list.setMinimumHeight(140)
        self._list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._list.currentItemChanged.connect(self._on_current_changed)
        scrolled = QScrollArea()
        scrolled.setWidgetResizable(True)
        scrolled.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scrolled.setWidget(self._list)
        layout.addWidget(scrolled, stretch=1)

        self._refresh_button = QPushButton("Refresh")
        self._refresh_button.setToolTip(
            "Re-list the entries (stacks and mosaics; subs/enhanced with "
            "'Show all frames') of the current project"
        )
        self._refresh_button.clicked.connect(self._on_refresh_clicked)
        self._show_all_button = QCheckBox("Show all frames")
        self._show_all_button.setToolTip(
            "Also list the subs and enhanced frames (default: stacks and "
            "mosaics only, newest first)"
        )
        self._show_all_button.toggled.connect(self._on_show_all_toggled)
        controls = QHBoxLayout()
        controls.addWidget(self._refresh_button)
        controls.addWidget(self._show_all_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> ViewerController:
        """The pure-layer viewer controller backing this list."""
        return self._controller

    @property
    def list_widget(self) -> QListWidget:
        """The entry list."""
        return self._list

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button (re-lists the entries)."""
        return self._refresh_button

    @property
    def show_all_button(self) -> QCheckBox:
        """The 'Show all frames' check box (the list filter toggle —
        image-enhance issue 05)."""
        return self._show_all_button

    @property
    def status_label(self) -> QLabel:
        """The inline status label (errors)."""
        return self._status_label

    def row_count(self) -> int:
        """The number of entry rows currently shown (test helper)."""
        return len(self._rows)

    def row_item(self, index: int) -> QListWidgetItem | None:
        """The list item at ``index`` (test helper)."""
        return self._list.item(index)

    def _row_line(self, index: int, line: int) -> str:
        widget = self._row_widget(index)
        if widget is None:
            return ""
        layout = widget.layout()
        if layout is None:
            return ""
        item = layout.itemAt(line)
        child = item.widget() if item is not None else None
        return child.text() if isinstance(child, QLabel) else ""

    def row_label(self, index: int) -> str:
        """The label line of the entry row at ``index`` (test helper)."""
        return self._row_line(index, 0)

    def row_subtitle(self, index: int) -> str:
        """The subtitle line (kind · session · jd · …) of the entry row at
        ``index`` (test helper; the row renders it with the kind bolded as
        rich text — see :func:`subtitle_rich`)."""
        return self._row_line(index, 1)

    def _row_widget(self, index: int) -> QWidget | None:
        item = self._list.item(index)
        if item is None:
            return None
        return self._list.itemWidget(item)

    def set_status(self, text: str, *, error: bool) -> None:
        """Set the inline status label (error styling when ``error``)."""
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)

    # -- rendering ---------------------------------------------------------------------

    def render_snapshot(self, snapshot: ViewerSnapshot) -> None:
        """Render a viewer snapshot into the list: rebuild the rows when the
        entry keys changed, sync the show-all toggle, select the current
        entry's row (without re-opening it)."""
        keys = tuple(s.key for s in snapshot.stacks)
        if keys != self._keys:
            self._keys = keys
            self._rebuild_rows(snapshot.stacks)
        self._updating = True
        try:
            if self._show_all_button.isChecked() != snapshot.show_all:
                self._show_all_button.setChecked(snapshot.show_all)
            if snapshot.current is not None and snapshot.current.key in self._rows:
                row = self._rows[snapshot.current.key]
                if self._list.currentItem() is not row:
                    self._list.setCurrentItem(row)
        finally:
            self._updating = False

    def _rebuild_rows(self, stacks: tuple[StackInfo, ...]) -> None:
        """Rebuild the entry rows from ``stacks`` (one row per listed entry —
        a stored frame or a file-based mosaic; the subtitle carries the entry
        kind, bolded at the front so it scans)."""
        self._rows = {}
        self._list.clear()
        for stack in stacks:
            row_widget = QWidget()
            row_layout = QVBoxLayout(row_widget)
            row_layout.setContentsMargins(8, 6, 8, 6)
            row_layout.setSpacing(2)
            label = QLabel(stack.label())
            subtitle = QLabel(subtitle_rich(stack))
            subtitle.setStyleSheet("color: #9a9996; font-size: 11px;")
            row_layout.addWidget(label)
            row_layout.addWidget(subtitle)
            item = QListWidgetItem()
            item.setData(_ROLE_KEY, stack.key)
            item.setData(_ROLE_FRAME_ID, stack.frame_id)
            item.setData(_ROLE_PATH, str(stack.path))
            item.setSizeHint(QSize(280, 46))
            self._list.addItem(item)
            self._list.setItemWidget(item, row_widget)
            self._rows[stack.key] = item

    # -- signal handlers -----------------------------------------------------------------

    def _on_current_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        """An entry row was selected -> open that entry (a stored frame by
        frame id, a file-based entry such as a mosaic by path; inline error
        on failure)."""
        if current is None or self._updating:
            return
        frame_id = current.data(_ROLE_FRAME_ID)
        if frame_id is not None:
            open_entry = lambda: self._controller.open_stack(frame_id)
        else:
            entry_path = current.data(_ROLE_PATH)
            if entry_path is None:
                return
            open_entry = lambda: self._controller.open_path(entry_path)
        try:
            open_entry()
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)

    def _on_refresh_clicked(self) -> None:
        """Refresh: re-list the entries (inline error on failure)."""
        try:
            self._controller.refresh_stacks()
        except EnhanceError as exc:
            self.set_status(str(exc), error=True)

    def _on_show_all_toggled(self, checked: bool) -> None:
        """'Show all frames' toggled: switch the controller's list filter
        (stacks + mosaics by default, all stored frames when on)."""
        if self._updating:
            return
        self._controller.set_show_all(checked)


class ImageViewer(QWidget):
    """The Enhance-view image viewer: entry list (stacks + file-based
    mosaics by default, newest-first; subs/enhanced behind the "show all"
    toggle) on the left, tone-mapped preview with zoom/pan on the right,
    driven by a pure
    :class:`~seestar_controller.enhance.viewer_controller.ViewerController`.

    Constructed with the controller (the app passes its shared instance; a
    fresh one is created when omitted, so the widget also works standalone).
    """

    def __init__(
        self,
        controller: ViewerController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = (
            controller if controller is not None else ViewerController()
        )
        self._invoke_on_main = invoke_on_main or _direct_invoke
        self._main_thread_id = threading.get_ident()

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

        self._controller.add_listener(self._on_snapshot)
        self._on_snapshot(self._controller.snapshot)

    # -- construction ------------------------------------------------------------

    def _build_left_pane(self) -> QWidget:
        self._entries = EntryListWidget(self._controller)
        return self._entries

    def _build_right_pane(self) -> QWidget:
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)

        self._canvas = ImageCanvas()
        self._placeholder = QLabel("no project")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setStyleSheet("color: #9a9996; font-size: 16px;")
        self._preview_stack = QStackedWidget()
        self._preview_stack.addWidget(self._placeholder)  # index 0
        self._preview_stack.addWidget(self._canvas)  # index 1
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
    def controller(self) -> ViewerController:
        """The pure-layer viewer controller backing this widget."""
        return self._controller

    @property
    def splitter(self) -> QSplitter:
        """The two-pane split."""
        return self._splitter

    @property
    def entries(self) -> EntryListWidget:
        """The left-pane entry list."""
        return self._entries

    @property
    def list_widget(self) -> QListWidget:
        """The entry list widget."""
        return self._entries.list_widget

    @property
    def canvas(self) -> ImageCanvas:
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
    def info_label(self) -> QLabel:
        """The info label under the preview (target/session/size)."""
        return self._info_label

    @property
    def status_label(self) -> QLabel:
        """The inline status label (left pane, errors)."""
        return self._entries.status_label

    @property
    def refresh_button(self) -> QPushButton:
        """The Refresh button (re-lists the entries)."""
        return self._entries.refresh_button

    @property
    def show_all_button(self) -> QCheckBox:
        """The 'Show all frames' check box (the list filter toggle)."""
        return self._entries.show_all_button

    def row_count(self) -> int:
        """The number of entry rows currently shown (test helper)."""
        return self._entries.row_count()

    def row_label(self, index: int) -> str:
        """The label of the entry row at ``index`` (test helper)."""
        return self._entries.row_label(index)

    def row_subtitle(self, index: int) -> str:
        """The plain-text subtitle (kind · session · jd · …) of the entry row
        at ``index`` (test helper; the row renders it with the kind bolded as
        rich text)."""
        return self._entries.row_subtitle(index)

    def set_status(self, text: str, *, error: bool) -> None:
        """Set the inline status label (error styling when ``error``)."""
        self._entries.set_status(text, error=error)

    # -- rendering ---------------------------------------------------------------------

    def _on_snapshot(self, snapshot: ViewerSnapshot) -> None:
        """Controller listener: marshal onto the main thread when the call
        comes from a worker thread (through the module-level
        :func:`invoke_on_main` — a zero-timer WITH the ``QApplication`` as
        context object), then re-render the entry list, the preview canvas,
        the placeholder and the labels. The queued callback is wrapped in a
        ``try/except RuntimeError`` guard, so a callback that outlives the
        widget (destroyed meanwhile) cannot crash the main loop (the
        qa-smoke issue-06 lesson)."""
        if threading.get_ident() != self._main_thread_id:

            def run() -> None:
                try:
                    self._on_snapshot(snapshot)
                except RuntimeError:
                    logger.debug("image viewer callback on a destroyed widget")

            invoke_on_main(run)
            return
        self._render(snapshot)

    def _render(self, snapshot: ViewerSnapshot) -> None:
        self._entries.render_snapshot(snapshot)

        # preview canvas + placeholder + info label
        if snapshot.project_name is None:
            self._canvas.clear()
            self._placeholder.setText("no project — open one in the Projects view")
            self._preview_stack.setCurrentWidget(self._placeholder)
            self._info_label.setText("")
        elif snapshot.preview is not None and snapshot.current is not None:
            try:
                self._canvas.set_pixmap(qpixmap_from_pil(snapshot.preview))
                self._preview_stack.setCurrentWidget(self._canvas)
                image = snapshot.image
                size = f"{image.width}×{image.height}px" if image is not None else ""
                self._info_label.setText(
                    f"{snapshot.current.label()} · {snapshot.current.subtitle()} · {size}"
                )
            except Exception:  # noqa: BLE001
                # a bad preview must never break the view
                self._canvas.clear()
                self._placeholder.setText("preview could not be rendered")
                self._preview_stack.setCurrentWidget(self._placeholder)
        else:
            self._canvas.clear()
            self._placeholder.setText("no frame open — select one on the left")
            self._preview_stack.setCurrentWidget(self._placeholder)
            self._info_label.setText("")

        # inline error
        if snapshot.error:
            self.set_status(snapshot.error, error=True)
        else:
            self.set_status("", error=False)
