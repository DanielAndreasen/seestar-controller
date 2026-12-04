"""Notification log dialog — the PySide6 WIDGET layer port of
:mod:`seestar_controller.ui.notification_log` (pyside6-migration ticket 02,
porting the ui-shell ticket 04 part 2).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.notifications`) or eagerly by the package
``__init__`` — the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

:class:`NotificationLogDialog` is the reviewable log behind the toasts: a
:class:`QDialog` listing the pure
:class:`~seestar_controller.ui.notifications.NotificationBus`'s
:meth:`~...notifications.NotificationBus.log` entries — time, severity,
source, title, message — newest first, with a **Clear** button that empties
the bus log. It is opened ONLY by the user (the toolbar notifications button
/ menu action, or a toast's "View" button) — background events never open it
(no modal dialogs for background events, spec user story 8).

Layout: a :class:`QDialog` titled "Notifications" with a top button row
(**Clear** left, **Close** right — the Qt stand-in for the Adw header bar)
above a :class:`QListWidget` (selection disabled, scrolls natively — the
stand-in for the Gtk.ScrolledWindow + ListBox). Each row is a two-line
widget: a dim caption line (time · severity · source) over the title +
message (``error`` / ``warning`` css classes ported as the ``cssClass``
dynamic property selected by :data:`DIALOG_STYLE`).
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.ui.notifications import (
    Notification,
    NotificationBus,
    NotificationSeverity,
)

#: Severity styling ported from the GTK css classes as Qt dynamic
#: properties selected by this stylesheet (set on the dialog).
DIALOG_STYLE = """
QLabel[cssClass="caption"] { color: #9a9996; font-size: 11px; }
QLabel[cssClass="error"] { color: #c01c28; }
QLabel[cssClass="warning"] { color: #b8860b; }
"""


class _NotificationItem(QListWidgetItem):
    """A log row item carrying its :class:`Notification` (test hook, the Qt
    counterpart of the GTK row's ``row.notification`` attribute)."""

    def __init__(self, notification: Notification) -> None:
        super().__init__()
        self.notification = notification


class NotificationLogDialog(QDialog):
    """The notification log: one row per bus entry (newest first) + Clear.

    Constructed with the pure :class:`~.notifications.NotificationBus`;
    present it with ``dialog.show()`` / ``dialog.exec()``.
    :meth:`refresh` rebuilds the rows from
    :meth:`~...notifications.NotificationBus.log` (call it when the dialog
    is opened; the Clear button refreshes too).
    """

    def __init__(self, bus: NotificationBus, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Notifications")
        self.setObjectName("notificationLogDialog")
        self.setMinimumSize(600, 420)
        self._bus = bus
        self._rows: list[_NotificationItem] = []

        layout = QVBoxLayout(self)

        top_row = QHBoxLayout()
        self._clear_button = QPushButton("Clear")
        self._clear_button.setObjectName("clearButton")
        self._clear_button.setToolTip("Clear the notification log")
        self._clear_button.clicked.connect(self._on_clear_clicked)
        top_row.addWidget(self._clear_button)
        top_row.addStretch(1)
        close_button = QPushButton("Close")
        close_button.setObjectName("closeButton")
        close_button.clicked.connect(self.reject)
        top_row.addWidget(close_button)
        layout.addLayout(top_row)

        self._list = QListWidget()
        self._list.setObjectName("notificationList")
        self._list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        layout.addWidget(self._list, stretch=1)

        self.setStyleSheet(DIALOG_STYLE)
        self.refresh()

    # -- public helpers (also used by the widget tests) ------------------------

    @property
    def bus(self) -> NotificationBus:
        """The pure bus this dialog lists."""
        return self._bus

    @property
    def clear_button(self) -> QPushButton:
        """The Clear button (empties the bus log)."""
        return self._clear_button

    @property
    def list_widget(self) -> QListWidget:
        """The list widget holding the log rows."""
        return self._list

    def rows(self) -> tuple[_NotificationItem, ...]:
        """The current rows, newest notification first."""
        return tuple(self._rows)

    def row_count(self) -> int:
        """The number of listed notifications."""
        return len(self._rows)

    def refresh(self) -> None:
        """Rebuild the rows from :meth:`~...notifications.NotificationBus.log`."""
        self._list.clear()
        self._rows = []
        for notification in self._bus.log():
            row = self._build_row(notification)
            self._rows.append(row)
            self._list.addItem(row)
            self._list.setItemWidget(row, self._build_row_widget(notification))

    # -- internals ---------------------------------------------------------------

    def _build_row(self, notification: Notification) -> _NotificationItem:
        """The list item for one notification (carries the record)."""
        return _NotificationItem(notification)

    def _build_row_widget(self, notification: Notification) -> QWidget:
        """One log row: a dim caption line (time · severity · source) over
        the title + message (error/warning class by severity)."""
        when = notification.timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        head = QLabel(
            f"{when}  ·  {notification.severity.value.upper()}  ·  {notification.source}"
        )
        head.setProperty("cssClass", "caption")
        text = (
            f"{notification.title}: {notification.message}"
            if notification.message
            else notification.title
        )
        body = QLabel(text)
        body.setWordWrap(True)
        if notification.severity == NotificationSeverity.ERROR:
            body.setProperty("cssClass", "error")
        elif notification.severity == NotificationSeverity.WARNING:
            body.setProperty("cssClass", "warning")
        else:
            body.setProperty("cssClass", "")
        box = QWidget()
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(12, 6, 12, 6)
        box_layout.setSpacing(2)
        box_layout.addWidget(head)
        box_layout.addWidget(body)
        return box

    def _on_clear_clicked(self, _checked: bool = False) -> None:
        """Clear button: empty the bus log and refresh the rows."""
        self._bus.clear()
        self.refresh()
