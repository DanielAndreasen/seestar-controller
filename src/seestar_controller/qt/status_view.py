"""The Status page widget — the passive scope/environment view (ui-layout
ticket 02).

This module imports ``PySide6`` at module top (it is a widget module, the
only place allowed to): it is never imported by the pure layer
(:mod:`seestar_controller.ui.state`) or eagerly by the package ``__init__``
— the pure layer stays toolkit-free and headless-testable (see
``tests/test_pyside6_boundary.py``).

ui-layout ticket 02 turns the new ``status`` navigation entry (a
placeholder since ui-layout ticket 01) into the real Status page. The
page composes the MOVED widgets — nothing is duplicated:

- the **connection panel** (:class:`~seestar_controller.qt.connection_panel.ConnectionPanel`
  — Connect/Disconnect + status) — moved OUT of the window toolbar, which
  keeps only the project/scope strip + Notifications + Settings;
- the **live preview stream**
  (:class:`~seestar_controller.qt.scope_panels.PreviewWidget`) — the preview
  lives on Status ONLY, also during a running night;
- the **scope toggles + telemetry**
  (:class:`~seestar_controller.qt.scope_panels.ScopeControlsPanel`) — dew
  heater switch + LP filter wheel toggle + dew-heater power slider + the
  "Scope status" telemetry group (temperature, battery/charging, …);
- the **weather readout**
  (:class:`~seestar_controller.qt.scope_panels.WeatherPanel`) — the latest
  weather-log values (+ Log now / Manual entry while a session is open);
- a **read-only preview of the plan/queue**
  (:class:`~seestar_controller.qt.queue_editor.QueueEditor` in
  ``read_only`` mode) — tonight's targets at a glance; editing stays on the
  Plan (Observe) page.

Layout: the connection panel on top; below it a horizontal splitter —
left a scroll area with the scope-controls + weather panels, right the
live preview above the read-only queue preview. All panels are driven by
the app's shared pure controllers passed in via
:func:`seestar_controller.qt.views.build_view` (the observe controller
carries the connection, the queue, the preview stream and the session).

Offline mode (offline-analysis ticket 01): :meth:`StatusView.set_scope_gated`
forwards the gate to the connection panel and the scope panels (disabled
+ the offline tooltip; the preview placeholder reads "live preview
unavailable in offline mode").
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from seestar_controller.observing.observe_controller import ObserveController
from seestar_controller.observing.queue_controller import PlanQueueController
from seestar_controller.ui.connection import ConnectionController
from seestar_controller.weather import WEATHER_POLL_INTERVAL_S, Fetcher

from .connection_panel import ConnectionPanel
from .queue_editor import QueueEditor
from .scope_panels import (
    WEATHER_POLL_INTERVAL_MS,
    PreviewWidget,
    ScopeControlsPanel,
    ShowToast,
    WeatherPanel,
)

#: Title of the read-only plan/queue group on the Status page.
QUEUE_GROUP_TITLE = "Plan queue (read-only)"

#: Left-pane width at construction (pixels; the user can drag the splitter).
LEFT_PANE_POSITION = 420


class StatusView(QWidget):
    """The Status page: connection panel + live preview + scope toggles and
    telemetry + weather + a read-only plan/queue preview.

    - ``connection_controller`` — the app's shared pure
      :class:`~seestar_controller.ui.connection.ConnectionController`
      (drives the connection panel);
    - ``observe_controller`` — the app's shared pure
      :class:`~seestar_controller.observing.observe_controller.ObserveController`
      (drives the preview, the scope panels and the weather panel — it
      carries the connection, the queue, the preview stream and the
      session);
    - ``queue_controller`` — the queue behind the read-only preview
      (defaults to the observe controller's own queue controller);
    - ``project`` — the store project the weather rows land in (defaults
      to the observe controller's project);
    - ``settings`` — an optional ``settings() -> mapping`` callable (the
      app page passes the live ``AppState.settings``); the weather panel
      resolves the DEFAULT location's coordinates from it;
    - ``show_toast`` — an optional ``show_toast(title)`` callable (the
      window passes its toast presenter); scope-toggle RPC errors are
      reported through it;
    - ``invoke_on_main`` — marshals worker-thread callbacks onto the Qt
      main thread (the app binds it to a zero-timer call);
    - ``weather_fetcher`` — the injectable Open-Meteo fetcher (None = the
      real urllib fetch — tests inject a fake, no network);
    - ``weather_poll_interval_ms`` / ``weather_interval_s`` — the weather
      poll timer interval / the logger cadence (see
      :class:`~seestar_controller.qt.scope_panels.WeatherPanel`).
    """

    def __init__(
        self,
        connection_controller: ConnectionController,
        observe_controller: ObserveController,
        *,
        queue_controller: PlanQueueController | None = None,
        project: Any = None,
        settings: Callable[[], Mapping[str, Any]] | None = None,
        show_toast: ShowToast | None = None,
        invoke_on_main: Callable[[Callable[[], None]], Any] | None = None,
        weather_fetcher: Fetcher | None = None,
        weather_poll_interval_ms: int = WEATHER_POLL_INTERVAL_MS,
        weather_interval_s: float = WEATHER_POLL_INTERVAL_S,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._connection_controller = connection_controller
        self._observe_controller = observe_controller
        self._queue_controller = (
            queue_controller
            if queue_controller is not None
            else observe_controller.queue_controller
        )
        self._project = project

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # the connection panel moved here from the window toolbar (ui-layout
        # ticket 02): Connect/Disconnect + status on top of the Status page
        connection_row = QWidget()
        connection_row_layout = QHBoxLayout(connection_row)
        connection_row_layout.setContentsMargins(12, 8, 12, 0)
        self._connection_panel = ConnectionPanel(connection_controller)
        connection_row_layout.addWidget(self._connection_panel)
        connection_row_layout.addStretch(1)
        layout.addWidget(connection_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter = splitter

        # left pane: the scope toggles + telemetry and the weather readout,
        # in a vertical scroll area (the same convention as the Observe
        # page's left pane — the pane scrolls on short windows instead of
        # clipping)
        left_pane = QWidget()
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(12)
        self._scope_controls = ScopeControlsPanel(
            observe_controller,
            show_toast=show_toast,
            invoke_on_main=invoke_on_main,
        )
        left_layout.addWidget(self._scope_controls)
        self._weather_panel = WeatherPanel(
            observe_controller,
            project=project,
            settings=settings,
            weather_fetcher=weather_fetcher,
            weather_poll_interval_ms=weather_poll_interval_ms,
            weather_interval_s=weather_interval_s,
            invoke_on_main=invoke_on_main,
        )
        left_layout.addWidget(self._weather_panel)
        left_layout.addStretch(1)
        self._left_pane_scroll = QScrollArea()
        self._left_pane_scroll.setObjectName("leftPaneScroll")
        self._left_pane_scroll.setWidgetResizable(True)
        self._left_pane_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._left_pane_scroll.setWidget(left_pane)
        splitter.addWidget(self._left_pane_scroll)

        # right pane: the live preview (Status only — also during a running
        # night) above the read-only plan/queue preview
        right_pane = QWidget()
        right_layout = QVBoxLayout(right_pane)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)
        self._preview = PreviewWidget(observe_controller, invoke_on_main=invoke_on_main)
        right_layout.addWidget(self._preview, stretch=1)
        queue_group = QGroupBox(QUEUE_GROUP_TITLE)
        queue_layout = QVBoxLayout(queue_group)
        self._queue_editor = QueueEditor(self._queue_controller, read_only=True)
        queue_layout.addWidget(self._queue_editor)
        right_layout.addWidget(queue_group)
        splitter.addWidget(right_pane)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([LEFT_PANE_POSITION, 760])

        layout.addWidget(splitter, stretch=1)

    # -- public helpers (also used by the widget tests) ------------------------

    @property
    def connection_controller(self) -> ConnectionController:
        """The pure connection controller behind the connection panel."""
        return self._connection_controller

    @property
    def observe_controller(self) -> ObserveController:
        """The pure observe controller driving the panels."""
        return self._observe_controller

    @property
    def queue_controller(self) -> PlanQueueController:
        """The plan-queue controller behind the read-only preview."""
        return self._queue_controller

    @property
    def connection_panel(self) -> ConnectionPanel:
        """The connection panel (Connect/Disconnect + status) — moved here
        from the window toolbar (ui-layout ticket 02)."""
        return self._connection_panel

    @property
    def preview(self) -> PreviewWidget:
        """The live preview widget (Status page only)."""
        return self._preview

    @property
    def scope_controls(self) -> ScopeControlsPanel:
        """The scope toggles + telemetry panel (dew heater, LP filter,
        power slider, Scope status)."""
        return self._scope_controls

    @property
    def weather_panel(self) -> WeatherPanel:
        """The weather readout + logging panel."""
        return self._weather_panel

    @property
    def queue_editor(self) -> QueueEditor:
        """The read-only plan/queue preview."""
        return self._queue_editor

    @property
    def splitter(self) -> QSplitter:
        """The two-pane split (scope/environment | preview + queue)."""
        return self._splitter

    @property
    def left_pane_scroll(self) -> QScrollArea:
        """The scroll area wrapping the left pane."""
        return self._left_pane_scroll

    def set_project(self, project: Any) -> None:
        """Set the project the weather panel logs into (the Start button of
        the Plan page uses the same project through the observe
        controller)."""
        self._project = project
        self._weather_panel.set_project(project)

    def set_scope_gated(self, gated: bool) -> None:
        """Gate/ungate the scope-dependent controls (offline-analysis ticket
        01, ported in pyside6-migration ticket 12): in offline mode the
        connection panel's Connect/Disconnect button and the scope toggles
        are disabled with the offline tooltip, and the preview placeholder
        reads "live preview unavailable in offline mode"; ungating
        re-renders from the current snapshot."""
        self._connection_panel.set_scope_gated(gated)
        self._preview.set_scope_gated(gated)
        self._scope_controls.set_scope_gated(gated)
