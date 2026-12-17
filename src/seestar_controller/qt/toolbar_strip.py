"""Toolbar strip widget — current project + scope stats (ui-layout ticket 01).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui`) or eagerly by the package ``__init__`` —
the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

The window's top toolbar carries, next to the Notifications + Settings
buttons, a :class:`ToolbarStrip`: the **current project name** (from the
pure :class:`~seestar_controller.ui.project_controller.ProjectController`) and,
**when connected**, the **scope stats** — temperature and battery/charging
— read from the connection controller's scope-state telemetry via the pure
:func:`~seestar_controller.ui.connection.describe_scope_telemetry` (ui-layout
spec: "the toolbar strip reads the connection controller's scope state
(telemetry: SoC/sensor temperature, battery level and charging state) and the
project controller's current project").

The strip is a thin observer, exactly like
:class:`~seestar_controller.qt.connection_panel.ConnectionPanel`: it
registers itself as a listener on the pure connection controller and the
project controller and re-renders from each
:class:`~seestar_controller.ui.connection.ConnectionSnapshot` /
:class:`~seestar_controller.ui.project_controller.ProjectEvent`. The app binds
both controllers' ``invoke_on_main`` to
:func:`seestar_controller.qt.app.invoke_on_main`, so the refreshes always run
on the Qt main thread even when the controllers call from worker threads.

Rendering rules (ui-layout ticket 01): the project name is always shown
(``"No project open"``, dimmed, when none is open); the scope-stats label is
shown only while connected AND telemetry is known — otherwise it is hidden,
so a disconnected window shows the project only.
"""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from seestar_controller.ui.connection import (
    ConnectionController,
    ConnectionSnapshot,
    ConnectionStatus,
    describe_scope_telemetry,
)
from seestar_controller.ui.project_controller import ProjectController, ProjectEvent

#: Placeholder text of the project label when no project is open.
NO_PROJECT_TEXT = "No project open"

#: Stylesheet: the project name stands out, the "no project" placeholder and
#: the scope stats are dimmed (the same ``cssClass`` dynamic-property pattern
#: as :mod:`.connection_panel`).
STRIP_STYLE = """
QLabel[cssClass="project-name"] { font-weight: 600; }
QLabel[cssClass="dim-label"] { color: #9a9996; }
"""


def _set_css_class(widget: QWidget, cls: str | None) -> None:
    """Set the widget's ``cssClass`` dynamic property to ``cls`` (or "" when
    None) and force a style re-evaluation (same helper as the connection
    panel's)."""
    widget.setProperty("cssClass", cls or "")
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


class ToolbarStrip(QWidget):
    """The toolbar strip: current project name + scope stats when connected.

    Constructed with the two pure controllers; the app adds it to the window
    toolbar. Listens to both controllers and re-renders on every change.
    """

    def __init__(
        self,
        connection_controller: ConnectionController,
        project_controller: ProjectController,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._connection_controller = connection_controller
        self._project_controller = project_controller

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(8)

        self._project_label = QLabel()
        self._project_label.setObjectName("projectLabel")
        layout.addWidget(self._project_label)

        self._scope_label = QLabel()
        self._scope_label.setObjectName("scopeStatsLabel")
        layout.addWidget(self._scope_label)

        self.setStyleSheet(STRIP_STYLE)

        connection_controller.add_listener(self.refresh_connection)
        project_controller.add_listener(self.refresh_project)
        self.refresh_connection(connection_controller.snapshot)
        self.refresh_project_name()

    # -- public helpers (also used by the widget tests) ------------------------

    @property
    def connection_controller(self) -> ConnectionController:
        """The pure connection controller backing the scope-stats label."""
        return self._connection_controller

    @property
    def project_controller(self) -> ProjectController:
        """The pure project controller backing the project-name label."""
        return self._project_controller

    @property
    def project_label(self) -> QLabel:
        """The current-project label."""
        return self._project_label

    @property
    def scope_stats_label(self) -> QLabel:
        """The scope-stats label (temperature, battery/charging; empty and
        hidden unless connected with known telemetry)."""
        return self._scope_label

    def refresh_connection(self, snapshot: ConnectionSnapshot) -> None:
        """Re-render the scope-stats label from a connection snapshot (the
        connection-controller listener callback — always on the main
        thread): shown only while CONNECTED with known telemetry."""
        if snapshot.status == ConnectionStatus.CONNECTED:
            text = describe_scope_telemetry(snapshot.scope_state)
        else:
            text = ""
        self._scope_label.setText(text)
        self._scope_label.setVisible(bool(text))

    def refresh_project(self, event: ProjectEvent) -> None:
        """Re-render the project label from a project event (the
        project-controller listener callback)."""
        self.refresh_project_name()

    def refresh_project_name(self) -> None:
        """Re-render the project label from the controller's current project
        (name, or the dimmed ``"No project open"`` placeholder)."""
        current = self._project_controller.current
        if current is not None:
            self._project_label.setText(current.name)
            _set_css_class(self._project_label, "project-name")
        else:
            self._project_label.setText(NO_PROJECT_TEXT)
            _set_css_class(self._project_label, "dim-label")
