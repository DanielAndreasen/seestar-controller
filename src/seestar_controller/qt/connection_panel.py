"""Connection panel widget — the PySide6 WIDGET layer port of
:mod:`seestar_controller.ui.connection_panel` (pyside6-migration ticket 02,
porting the ui-shell ticket 03 header panel).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.state` / :mod:`.connection`) or eagerly by the
package ``__init__`` — the pure layer stays toolkit-free and headless-testable
(see ``tests/test_pyside6_boundary.py``).

Layout: a horizontal :class:`QWidget` (a :class:`QHBoxLayout` with spacing 8)
packed into the window's top :class:`QToolBar` (the Qt stand-in for the GTK
header bar's ``pack_start`` slot) holding:

- a :class:`QPushButton` that acts as Connect / Disconnect and reflects the
  state:

  =================  =========================  ==========================
  state              button                     styling
  =================  =========================  ==========================
  ``disconnected``   "Connect"                  default, enabled
  ``connecting``     "Connecting…"              disabled
  ``connected``      "Disconnect"               ``suggested-action`` class, enabled
  ``reconnecting``   "Reconnecting…"            disabled
  ``error``          "Retry"                    ``error`` class, enabled
  =================  =========================  ==========================

  The GTK css classes are ported as Qt dynamic properties
  (``cssClass="suggested-action"`` / ``"error"`` on the button) selected by
  the panel stylesheet (:data:`PANEL_STYLE`).

- a status :class:`QLabel` next to it: "Disconnected" /
  "Connecting to <ip>…" / "Connected — mode …, target …" (the Scope's
  current state on a successful connect, formatted by the pure
  :func:`~seestar_controller.ui.connection.describe_scope_state`) /
  "Link lost — reconnecting…" / "Connection error: <message>" (``error``
  class; ``connected`` gets ``success``, the rest ``dim-label``).

The panel is a thin observer: it registers itself as a listener on the pure
:class:`~seestar_controller.ui.connection.ConnectionController` and re-renders
from each :class:`~...connection.ConnectionSnapshot`. The app binds the
controller's ``invoke_on_main`` to
:func:`seestar_controller.qt.app.invoke_on_main` — a zero-timer WITH the
``QApplication`` as context object, marshalling onto the Qt main thread — so
:meth:`refresh` always runs on the main thread even when the controller calls
from its worker threads.

Offline mode (offline-analysis ticket 01): :meth:`set_scope_gated` gates the
Connect/Disconnect button — while gated (offline mode) the button is disabled
with the offline tooltip regardless of the connection status, and
:meth:`refresh` re-applies the gate on every snapshot, so the button can never
be clicked in offline mode.
"""

from __future__ import annotations

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from seestar_controller.ui.connection import (
    ConnectionController,
    ConnectionSnapshot,
    ConnectionStateError,
    ConnectionStatus,
    describe_scope_state,
)
from seestar_controller.ui.mode import OFFLINE_SCOPE_TOOLTIP

#: Button label / icon per connection status (icon names are freedesktop
#: theme names; offscreen/minimal themes simply show no icon — the label
#: carries the meaning).
_BUTTON_CONTENT: dict[ConnectionStatus, tuple[str, str]] = {
    ConnectionStatus.DISCONNECTED: ("Connect", "network-wired-symbolic"),
    ConnectionStatus.CONNECTING: ("Connecting…", "content-loading-symbolic"),
    ConnectionStatus.CONNECTED: ("Disconnect", "media-playback-stop-symbolic"),
    ConnectionStatus.RECONNECTING: ("Reconnecting…", "content-loading-symbolic"),
    ConnectionStatus.ERROR: ("Retry", "view-refresh-symbolic"),
}

#: The css classes the GTK panel toggled, ported as Qt dynamic properties
#: selected by this stylesheet (set on the panel, inherited by children).
PANEL_STYLE = """
QPushButton[cssClass="suggested-action"] { font-weight: 600; }
QPushButton[cssClass="error"] { color: #c01c28; font-weight: 600; }
QLabel[cssClass="error"] { color: #c01c28; }
QLabel[cssClass="success"] { color: #26a269; }
QLabel[cssClass="dim-label"] { color: #9a9996; }
"""

def _set_css_class(widget: QWidget, cls: str | None) -> None:
    """Set the widget's ``cssClass`` dynamic property to ``cls`` (or "" when
    None) and force a style re-evaluation, so the stylesheet selector
    re-applies."""
    widget.setProperty("cssClass", cls or "")
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


class ConnectionPanel(QWidget):
    """The toolbar connection panel: Connect/Disconnect button + status
    label, driven by a pure-layer :class:`~.connection.ConnectionController`.

    Constructed with the controller; the app adds it to the window toolbar.
    """

    def __init__(self, controller: ConnectionController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        #: offline-analysis ticket 01: while gated (offline mode) the
        #: Connect/Disconnect button is disabled with the offline tooltip
        self._scope_gated = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(8)

        self._button = QPushButton()
        self._button.setObjectName("connectionButton")
        self._button.clicked.connect(self._on_clicked)
        layout.addWidget(self._button)

        self._status_label = QLabel()
        self._status_label.setObjectName("connectionStatusLabel")
        layout.addWidget(self._status_label, stretch=1)

        self.setStyleSheet(PANEL_STYLE)

        controller.add_listener(self.refresh)
        self.refresh(controller.snapshot)

    # -- public helpers (also used by the widget tests) ------------------------

    @property
    def controller(self) -> ConnectionController:
        """The pure-layer connection controller backing this panel."""
        return self._controller

    @property
    def button(self) -> QPushButton:
        """The Connect/Disconnect button."""
        return self._button

    @property
    def status_label(self) -> QLabel:
        """The status label (state text + scope state when connected)."""
        return self._status_label

    @property
    def scope_gated(self) -> bool:
        """Whether the panel is gated by offline mode (offline-analysis
        ticket 01): the Connect/Disconnect button is disabled with the
        offline tooltip."""
        return self._scope_gated

    def set_scope_gated(self, gated: bool) -> None:
        """Gate/ungate the Connect/Disconnect button (offline-analysis ticket
        01): in offline mode the button is disabled and carries the offline
        tooltip, whatever the connection status; ungating re-renders from the
        current snapshot."""
        self._scope_gated = bool(gated)
        self.refresh(self._controller.snapshot)

    def refresh(self, snapshot: ConnectionSnapshot) -> None:
        """Re-render the panel from a :class:`~.connection.ConnectionSnapshot`
        (the controller listener callback — always on the main thread)."""
        status = snapshot.status
        label, icon = _BUTTON_CONTENT[status]
        self._button.setText(label)
        themed = QIcon.fromTheme(icon)
        self._button.setIcon(themed if not themed.isNull() else QIcon())
        _set_css_class(self._button, None)
        if status == ConnectionStatus.CONNECTED:
            _set_css_class(self._button, "suggested-action")
        elif status == ConnectionStatus.ERROR:
            _set_css_class(self._button, "error")
        self._button.setEnabled(
            status
            in (
                ConnectionStatus.DISCONNECTED,
                ConnectionStatus.CONNECTED,
                ConnectionStatus.ERROR,
            )
        )
        self._button.setToolTip(
            f"Connect to the scope at {snapshot.scope_ip}"
            if status == ConnectionStatus.DISCONNECTED
            else "Disconnect from the scope"
            if status == ConnectionStatus.CONNECTED
            else label
        )
        # offline-analysis ticket 01: the offline gate wins over the status
        if self._scope_gated:
            self._button.setEnabled(False)
            self._button.setToolTip(OFFLINE_SCOPE_TOOLTIP)

        if status == ConnectionStatus.DISCONNECTED:
            text = "Disconnected"
        elif status == ConnectionStatus.CONNECTING:
            text = f"Connecting to {snapshot.scope_ip}…"
        elif status == ConnectionStatus.CONNECTED:
            text = f"Connected to {snapshot.scope_ip} — {describe_scope_state(snapshot.scope_state)}"
        elif status == ConnectionStatus.RECONNECTING:
            text = "Link lost — reconnecting…"
        else:  # ERROR
            text = f"Connection error: {snapshot.error or 'unknown error'}"
        self._status_label.setText(text)
        _set_css_class(self._status_label, None)
        if status == ConnectionStatus.ERROR:
            _set_css_class(self._status_label, "error")
        elif status == ConnectionStatus.CONNECTED:
            _set_css_class(self._status_label, "success")
        else:
            _set_css_class(self._status_label, "dim-label")

    # -- internals ---------------------------------------------------------------

    def _on_clicked(self, _checked: bool = False) -> None:
        """Button click: connect from disconnected/error, disconnect otherwise."""
        status = self._controller.status
        if status in (ConnectionStatus.DISCONNECTED, ConnectionStatus.ERROR):
            try:
                self._controller.connect()
            except ConnectionStateError:
                pass  # a racing double-click — the state machine rejects it
        else:
            self._controller.disconnect()
