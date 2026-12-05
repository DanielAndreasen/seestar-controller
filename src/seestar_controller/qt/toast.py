"""Toast presenter — the PySide6 WIDGET layer for ui-shell ticket 04's
notification plumbing (pyside6-migration ticket 01).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.notifications` / :mod:`.connection` / …) or
eagerly by the package ``__init__`` — the pure layer stays toolkit-free and
headless-testable (see ``tests/test_pyside6_boundary.py``).

:class:`NotificationToasts` bridges the pure
:class:`~seestar_controller.ui.notifications.NotificationBus` to a
:class:`ToastArea`: every bus notification becomes a **non-modal** toast —
a transient label at the bottom of the window that auto-dismisses after a
severity-based timeout (:data:`TOAST_TIMEOUTS` — errors stay the longest,
the Adw default was 5 s) and optionally carries a "View" button that opens
the notification log (``on_open_log``). Bus callbacks may arrive from worker
threads (device event handlers run on the link's reader thread), so the
toast is created through the ``invoke_on_main`` callable — the app binds it
to a zero-timer marshalling onto the Qt main thread (see
:func:`seestar_controller.qt.app.invoke_on_main`), the same pattern as
:mod:`seestar_controller.ui.connection`.

The toast area is duck-typed (anything with ``add_toast``/``show_toast``),
so tests can pass a fake; the created toasts are also recorded in
:attr:`NotificationToasts.toasts` as a test hook.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from seestar_controller.ui.notifications import (
    Notification,
    NotificationBus,
    NotificationSeverity,
)

logger = logging.getLogger(__name__)

#: Toast auto-dismiss timeout (seconds) per severity — errors stay longest
#: (documented choice; Adw's own default was 5 s).
TOAST_TIMEOUTS: dict[NotificationSeverity, int] = {
    NotificationSeverity.INFO: 5,
    NotificationSeverity.WARNING: 7,
    NotificationSeverity.ERROR: 10,
}

#: Default toast timeout when the severity is unknown.
DEFAULT_TOAST_TIMEOUT = 5


def toast_title(notification: Notification) -> str:
    """The toast title: ``"<title>: <message>"`` (or just the title)."""
    if notification.message:
        return f"{notification.title}: {notification.message}"
    return notification.title


def _direct_invoke(callback: Callable[[], None]) -> None:
    callback()


class ToastArea(QFrame):
    """A bottom-of-window toast area: a vertical stack of transient toast
    rows (label + optional "View" button), each auto-hidden after its
    timeout. This is the Qt stand-in for libadwaita's ``Adw.ToastOverlay``.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("toastArea")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(8, 4, 8, 4)
        self._layout.setSpacing(4)
        self._toasts: list[QWidget] = []
        self.hide()  # empty area is invisible

    @property
    def toasts(self) -> list[QWidget]:
        """The currently visible toast rows (test hook)."""
        return list(self._toasts)

    def add_toast(self, toast: QWidget, timeout_s: int) -> None:
        """Add a toast row; auto-hide it after ``timeout_s`` seconds."""
        self._toasts.append(toast)
        self._layout.addWidget(toast)
        self.show()
        if timeout_s > 0:
            # context object = this area: the timer must fire in the thread
            # this area lives in, even if add_toast is ever called from a
            # worker thread
            QTimer.singleShot(timeout_s * 1000, self, lambda t=toast: self._dismiss(t))

    def _dismiss(self, toast: QWidget) -> None:
        if toast in self._toasts:
            self._toasts.remove(toast)
            self._layout.removeWidget(toast)
            toast.hide()
            toast.deleteLater()
        if not self._toasts:
            self.hide()

    def dismiss_all(self) -> None:
        """Dismiss every toast immediately (test hook / shutdown)."""
        for toast in list(self._toasts):
            self._dismiss(toast)


class NotificationToasts:
    """Shows pure-bus notifications as non-modal toasts on a :class:`ToastArea`.

    - ``bus`` — the pure :class:`~.notifications.NotificationBus`;
    - ``area`` — the :class:`ToastArea` (duck-typed: anything with
      ``add_toast(toast, timeout)`` — tests pass a fake);
    - ``invoke_on_main`` — marshals the bus callback onto the main thread
      (the app binds it to a zero-timer call); default: direct call;
    - ``on_open_log`` — optional callback for the toast's "View" button
      (any return value is ignored — e.g. the window's open method returns
      the dialog).

    Use :meth:`detach` to stop listening.
    """

    def __init__(
        self,
        bus: NotificationBus,
        area: Any,
        *,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        on_open_log: Callable[[], Any] | None = None,
    ) -> None:
        self._bus = bus
        self._area = area
        self._invoke_on_main = invoke_on_main or _direct_invoke
        self._on_open_log = on_open_log
        #: test hook: every toast widget created by this presenter, in order
        self.toasts: list[QWidget] = []
        bus.add_listener(self._on_notification)

    @property
    def bus(self) -> NotificationBus:
        """The pure bus this presenter listens to."""
        return self._bus

    @property
    def area(self) -> Any:
        """The toast area (duck-typed) toasts are added to."""
        return self._area

    def detach(self) -> None:
        """Stop listening on the bus (idempotent)."""
        self._bus.remove_listener(self._on_notification)

    def show_toast(
        self, title: str, *, severity: NotificationSeverity = NotificationSeverity.INFO
    ) -> None:
        """Show an ad-hoc toast with ``title`` — the ``show_toast(title)``
        callable the app window passes down to views (e.g. the Enhance page's
        solve panel reports its outcomes through it). Marshalled onto the
        main thread when called from a worker thread."""
        self._invoke_on_main(
            self._guarded(
                lambda: self._show(
                    Notification(severity, title, "", "gui")  # source: the gui shell
                )
            )
        )

    # -- internals ---------------------------------------------------------------

    def _guarded(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Wrap ``fn`` in a ``try/except RuntimeError`` guard, so a queued
        callback that outlives the toast area (destroyed meanwhile) cannot
        crash the main loop (the qa-smoke issue-06 lesson)."""

        def run() -> None:
            try:
                fn()
            except RuntimeError:
                logger.debug("notification toast callback on a destroyed widget")

        return run

    def _on_notification(self, notification: Notification) -> None:
        """Bus listener — may run on a worker thread; marshal to main."""
        self._invoke_on_main(self._guarded(lambda: self._show(notification)))

    def _show(self, notification: Notification) -> None:
        """Create the toast row and add it to the area (main thread)."""
        row = QFrame()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(8, 4, 8, 4)
        label = QLabel(toast_title(notification))
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row_layout.addWidget(label)
        on_open_log = self._on_open_log
        if on_open_log is not None:
            button = QPushButton("View")
            button.clicked.connect(lambda _checked=False, cb=on_open_log: cb())
            row_layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignRight)
        timeout = TOAST_TIMEOUTS.get(notification.severity, DEFAULT_TOAST_TIMEOUT)
        self.toasts.append(row)
        self._area.add_toast(row, timeout)
