"""The catalog-assist suggestions panel — the PySide6 port of
:mod:`seestar_controller.photometry.suggestions_panel` (pyside6-migration
ticket 04).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.photometry.suggest` / :mod:`.picking`) or eagerly
by the package ``__init__`` — the pure layer stays toolkit-free and
headless-testable (see ``tests/test_pyside6_boundary.py``).

Qt counterparts of the GTK widgets:

- the heading + **Search** :class:`QPushButton` + **sort** :class:`QComboBox`
  (issue 07: nearest-first / brightest-first / closest-in-magnitude-to-the
  target — mapped onto :data:`~seestar_controller.photometry.suggest.SORT_MODES`)
  + the **radius** :class:`QLabel` sit in one :class:`QHBoxLayout`;
- the suggestions list is a :class:`QListWidget` with one row widget per
  :class:`~seestar_controller.photometry.suggest.CompSuggestion` (the
  description label + an **Add** :class:`QPushButton`; issue 08: an
  out-of-frame suggestion — ``in_frame=False`` — is greyed out and its Add
  button disabled, never offered as an addable comp);
- the **status** :class:`QLabel` (error styling via a stylesheet + an
  ``error`` property, the Qt counterpart of the GTK ``error`` css class).

:class:`SuggestionsPanel` is a thin observer over the pure
:class:`~seestar_controller.photometry.suggest.SuggestionController`: the
catalog search BLOCKS on the network, so the panel runs it on a daemon
worker thread and marshals the listener notifications back onto the Qt main
thread through ``invoke_on_main`` — a zero-timer WITH the ``QApplication``
as context object (:func:`seestar_controller.qt.viewer.invoke_on_main`, the
same pattern as :func:`seestar_controller.qt.app.invoke_on_main`). The panel
also registers its worker-thread :meth:`search` as the controller's
``search_runner``, so the AUTOMATIC searches (target pick changed, radius
changed) go through the worker thread too — never on the main loop.

The panel re-renders on every frozen
:class:`~seestar_controller.photometry.suggest.SuggestionSnapshot`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.photometry.suggest import (
    SORT_MODES,
    CompSuggestion,
    SuggestionController,
    SuggestionError,
    SuggestionSnapshot,
)

from .viewer import invoke_on_main

logger = logging.getLogger(__name__)

#: The module-level marshalling helper under a non-shadowed name (the widget
#: constructor takes an ``invoke_on_main`` parameter of the same name).
_qt_invoke_on_main = invoke_on_main

#: The sort combo's labels, in :data:`~seestar_controller.photometry.suggest.SORT_MODES`
#: order ("distance", "magnitude", "closest_mag" — issue 07).
SORT_LABELS = ("Nearest first", "Brightest first", "Closest mag to target")

#: Item-data role carrying the suggestion index on a list row.
_ROLE_SUGGESTION_INDEX = int(Qt.ItemDataRole.UserRole)

_STATUS_STYLES = {
    "error": "color: #c01c28;",
    "dim": "color: #9a9996;",
}


class SuggestionsPanel(QWidget):
    """The catalog-assist panel: Search button + sort combo (issue 07) +
    suggestions list (one Add button per row) + status label, observing a
    :class:`~seestar_controller.photometry.suggest.SuggestionController`.

    Constructed with the shared suggestion controller (the app passes it; a
    fresh standalone one is created when omitted, so the widget also works
    alone). ``invoke_on_main`` marshals worker-thread notifications onto the
    Qt main thread (default:
    :func:`seestar_controller.qt.viewer.invoke_on_main` — a zero-timer WITH
    the ``QApplication`` as context object).
    """

    def __init__(
        self,
        suggest_controller: SuggestionController | None = None,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if suggest_controller is None:
            suggest_controller = SuggestionController()
        self._controller = suggest_controller
        self._invoke_on_main = invoke_on_main or _qt_invoke_on_main
        self._main_thread_id = threading.get_ident()
        self._search_thread: threading.Thread | None = None
        self._updating = False  # guard against programmatic signal loops
        # This panel drives the automatic searches (target pick changed, radius
        # changed): they run on the worker thread below, never on the Qt main
        # loop (the pure refresh() blocks on the catalog lookup).
        suggest_controller.search_runner = self.search

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        heading = QLabel("Catalog comps")
        heading.setStyleSheet("font-weight: bold; font-size: 15px;")
        layout.addWidget(heading)

        search_row = QHBoxLayout()
        self._search_button = QPushButton("Search")
        self._search_button.setToolTip(
            "List the standard stars near the target pick from the catalog "
            "(within the configured comp-search radius)"
        )
        self._search_button.clicked.connect(self._on_search_clicked)
        search_row.addWidget(self._search_button)
        # issue 07: sort control next to Search — nearest-first (default),
        # brightest-first, or closest in magnitude to the target pick
        self._sort_dropdown = _SortComboBox(self._controller.sort_mode)
        self._sort_dropdown.setToolTip(
            "Sort the catalog comp suggestions (re-sorts the current list, no new search)"
        )
        self._sort_dropdown.currentIndexChanged.connect(self._on_sort_selected)
        search_row.addWidget(self._sort_dropdown)
        self._radius_label = QLabel(self._radius_text())
        self._radius_label.setStyleSheet("color: #9a9996; font-size: 11px;")
        search_row.addWidget(self._radius_label, stretch=1)
        layout.addLayout(search_row)

        self._list = QListWidget()
        self._list.setMinimumWidth(260)
        self._list.setMinimumHeight(60)
        self._list.setMaximumHeight(180)
        scrolled = QScrollArea()
        scrolled.setWidgetResizable(True)
        scrolled.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scrolled.setWidget(self._list)
        layout.addWidget(scrolled)

        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self._status_label)

        self._controller.add_listener(self._on_snapshot)
        self._render(self._controller.snapshot)

    # -- public helpers (also used by the widget tests) ------------------------------

    @property
    def controller(self) -> SuggestionController:
        """The pure-layer suggestion controller backing this panel."""
        return self._controller

    @property
    def suggest_controller(self) -> SuggestionController:
        """Alias of :attr:`controller`."""
        return self._controller

    @property
    def list_widget(self) -> QListWidget:
        """The suggestions list."""
        return self._list

    @property
    def search_button(self) -> QPushButton:
        """The Search button (starts the catalog lookup on a worker thread)."""
        return self._search_button

    @property
    def sort_dropdown(self):
        """The sort combo next to Search (issue 07): its selection maps to
        :data:`~seestar_controller.photometry.suggest.SORT_MODES` via
        :data:`SORT_LABELS`."""
        return self._sort_dropdown

    @property
    def status_label(self) -> QLabel:
        """The status label (suggestion count / clean catalog error)."""
        return self._status_label

    @property
    def radius_label(self) -> QLabel:
        """The label showing the configured comp-search radius (plus the open
        frame's WCS-derived FOV radius when solved — issue 08)."""
        return self._radius_label

    def suggestion_rows(self) -> list[QListWidgetItem]:
        """The current suggestion rows (each carries its ``suggestion_index``
        in the item-data role and an Add button in its row widget's
        ``add_button`` attribute)."""
        return [self._list.item(i) for i in range(self._list.count())]

    def row_add_button(self, index: int) -> QPushButton | None:
        """The Add button of the suggestion row at ``index`` (test helper)."""
        item = self._list.item(index)
        if item is None:
            return None
        widget = self._list.itemWidget(item)
        return getattr(widget, "add_button", None) if widget is not None else None

    def run_search(self) -> SuggestionSnapshot:
        """Run the catalog search SYNCHRONOUSLY (blocks on the lookup) and
        return the new snapshot — this is what the worker thread runs; tests
        may call it directly."""
        return self._controller.refresh()

    def search(self) -> threading.Thread:
        """Start the catalog search on a daemon worker thread (the pure
        ``refresh()`` blocks on the network); returns the thread, so callers
        (tests) can ``join()`` it. Re-entrant: a search already running is not
        restarted."""
        if self._search_thread is not None and self._search_thread.is_alive():
            return self._search_thread
        thread = threading.Thread(
            target=self.run_search, name="photometry-comp-search", daemon=True
        )
        self._search_thread = thread
        thread.start()
        return thread

    def set_status(self, text: str, *, error: bool) -> None:
        """Set the status label (error styling when ``error``)."""
        self._status_label.setText(text)
        self._status_label.setStyleSheet(_STATUS_STYLES["error" if error else "dim"])
        self._status_label.setProperty("error", error)

    # -- internals ---------------------------------------------------------------------

    def _radius_text(self, snapshot: SuggestionSnapshot | None = None) -> str:
        """The radius label text: the configured comp-search radius, plus the
        open frame's WCS-derived FOV radius when solved (issue 08)."""
        text = f"radius {self._controller.radius_deg:g}°"
        fov = (
            snapshot.frame_fov_deg
            if snapshot is not None
            else self._controller.frame_fov_radius_deg
        )
        if fov is not None:
            text += f" · frame FOV {fov:.3g}°"
        return text

    def _on_search_clicked(self) -> None:
        self.set_status("searching the catalog…", error=False)
        self.search()

    def _on_sort_selected(self, index: int) -> None:
        """Sort combo handler (issue 07): map the selected label to a
        :data:`~seestar_controller.photometry.suggest.SORT_MODES` mode and set
        it on the controller — the setter re-sorts the current suggestions
        client-side and notifies, so the rows re-render in the new order (no
        new catalog lookup)."""
        if self._updating or not 0 <= index < len(SORT_MODES):
            return
        mode = SORT_MODES[index]
        if mode != self._controller.sort_mode:
            self._controller.sort_mode = mode

    def _on_add_clicked(self, button: QPushButton) -> None:
        index = getattr(button, "suggestion_index", None)
        if index is None:
            return
        try:
            spec = self._controller.add_suggestion(index)
        except SuggestionError as exc:
            self.set_status(str(exc), error=True)
            return
        self.set_status(f"added comp {spec.describe()}", error=False)

    def _marshal(self, render: Callable[[], None]) -> None:
        """Run ``render`` on the main thread — directly when already there,
        marshalled through ``self._invoke_on_main`` (a zero-timer WITH the
        ``QApplication`` as context object, so the callback lands on the Qt
        main thread even when the listener was called from a worker). The
        callback is wrapped in a ``try/except RuntimeError`` guard at EVERY
        call site, so a queued callback that outlives the widget (destroyed
        meanwhile) cannot crash the main loop (the qa-smoke issue-06
        lesson)."""

        def run() -> None:
            try:
                render()
            except RuntimeError:
                logger.debug("suggestions panel callback on a destroyed widget")

        if threading.get_ident() == self._main_thread_id:
            run()
        else:
            self._invoke_on_main(run)

    def _on_snapshot(self, snapshot: SuggestionSnapshot) -> None:
        """Suggestion-controller listener: render on the Qt main thread (the
        search runs on a worker thread, so marshal through
        ``self._invoke_on_main``; on the main thread render directly)."""
        self._marshal(lambda: self._render(snapshot))

    def _render(self, snapshot: SuggestionSnapshot) -> None:
        """Render a frozen snapshot: rebuild the suggestion rows and the
        status label."""
        self._radius_label.setText(self._radius_text(snapshot))
        # keep the sort combo in sync with the controller's sort mode (e.g.
        # when it was changed elsewhere); setting the same value is a no-op
        # for the handler (guarded by ``_updating``)
        if snapshot.sort_mode in SORT_MODES:
            selected = SORT_MODES.index(snapshot.sort_mode)
            self._updating = True
            try:
                if self._sort_dropdown.currentIndex() != selected:
                    self._sort_dropdown.setCurrentIndex(selected)
            finally:
                self._updating = False
        self._list.clear()
        for index, suggestion in enumerate(snapshot.suggestions):
            item, row_widget = self._make_item(index, suggestion)
            self._list.addItem(item)
            self._list.setItemWidget(item, row_widget)
        if snapshot.error is not None:
            self.set_status(snapshot.error, error=True)
        elif snapshot.target is None:
            self.set_status("pick a target first — then search for comps", error=False)
        else:
            n = len(snapshot.suggestions)
            text = f"{n} standard(s) within {snapshot.radius_deg:g}° of the target"
            if snapshot.out_of_frame_count:
                text += f" ({snapshot.out_of_frame_count} outside the frame)"
            self.set_status(text, error=False)

    def _make_item(
        self, index: int, suggestion: CompSuggestion
    ) -> tuple[QListWidgetItem, QWidget]:
        """One suggestion row: the ``(item, row_widget)`` pair — the row widget
        carries the description label + an Add button. Issue 08: an
        out-of-frame suggestion (``in_frame=False``) is greyed and its Add
        button disabled — it is listed for context but never addable."""
        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(8, 4, 8, 4)
        row_layout.setSpacing(6)
        label = QLabel(suggestion.describe())
        label.setWordWrap(True)
        if not suggestion.in_frame:
            label.setStyleSheet("color: #9a9996;")
            label.setEnabled(False)
        row_layout.addWidget(label, stretch=1)
        add_button = QPushButton("Add")
        add_button.setToolTip("Add this standard star as a comparison-star pick")
        if not suggestion.in_frame:
            # issue 08: outside the open frame's FOV — not offered as an
            # addable comp (the pure layer refuses it too)
            add_button.setEnabled(False)
            add_button.setToolTip(
                "Outside the open frame's footprint (FOV) — not addable as a comp"
            )
        add_button.suggestion_index = index  # ty: ignore[missing-attribute]
        add_button.clicked.connect(lambda _c=False, b=add_button: self._on_add_clicked(b))
        row_layout.addWidget(add_button)
        row_widget.add_button = add_button  # ty: ignore[missing-attribute]
        item = QListWidgetItem()
        item.setData(_ROLE_SUGGESTION_INDEX, index)
        item.setData(Qt.ItemDataRole.UserRole + 1, suggestion.in_frame)
        item.setSizeHint(QSize(260, 30))
        return item, row_widget


class _SortComboBox(QComboBox):
    """The sort combo, pre-filled with :data:`SORT_LABELS` and initialized to
    the controller's current sort mode (issue 07)."""

    def __init__(self, sort_mode: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.addItems(list(SORT_LABELS))
        if sort_mode in SORT_MODES:
            self.setCurrentIndex(SORT_MODES.index(sort_mode))
