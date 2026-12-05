"""Pure UI layer — toolkit-free app controllers (``.scratch/ui-shell/spec.md``).

Since pyside6-migration ticket 11 removed the GTK widget layer, this package
is PURE ONLY: every module imports neither ``gi`` nor ``PySide6`` (enforced by
tests/test_pyside6_boundary.py). The widget layer lives in
:mod:`seestar_controller.qt` (PySide6) and is launched with
``seestar-controller gui``.

- **Pure layer** — :mod:`.state`: app state + navigation controller
  (:class:`~.state.AppState`, the five :class:`~.state.View`\\ s, window
  geometry, dark-theme flag, the settings dict, JSON persistence under the
  app config dir), :mod:`.settings`: the settings-dialog controller
  (:class:`~.settings.SettingsController`, :func:`~.settings.validate_settings`
  / :func:`~.settings.flag_settings`, :class:`~.settings.SettingsFieldError`),
  :mod:`.connection`: the connection state machine
  (:class:`~.connection.ConnectionController`, :class:`~.connection.ConnectionStatus`,
  :class:`~.connection.ConnectionSnapshot`, :class:`~.connection.ConnectionStateError`,
  :func:`~.connection.describe_scope_state`), :mod:`.notifications`:
  the notification bus + controller (:class:`~.notifications.NotificationBus`,
  :class:`~.notifications.Notification`, :class:`~.notifications.NotificationSeverity`,
  :class:`~.notifications.NotificationController`, ticket 04), and
  :mod:`.project_controller`: the project controller
  (:class:`~.project_controller.ProjectController`,
  :class:`~.project_controller.ProjectEvent`,
  :func:`~.project_controller.ProjectListener`, projects-view ticket 01 —
  wraps the store's create/open/list against the settings project root,
  holds the current project, persists ``last_project``, restores it on
  startup), and :mod:`.mode`: the app/window mode flag
  (:class:`~.mode.AppMode`, :class:`~.mode.ModeController`,
  :func:`~.mode.ModeListener`, :data:`~.mode.SCOPE_ACTIONS`,
  offline-analysis ticket 01 — ``offline`` vs ``connected``, the
  offline-open path that never touches the link layer, and the pure
  scope-action gating helpers), and :mod:`.recent`: the recent-projects
  list (:class:`~.recent.RecentProjects`, :class:`~.recent.RecentEntry`,
  :func:`~.recent.load_recent` / :func:`~.recent.save_recent` /
  :func:`~.recent.record_recent`, offline-analysis ticket 03 — persisted in
  the app config dir, atomic writes, capped most-recent-first dedup by
  path). All import **nothing** from ``gi`` or ``PySide6`` — stdlib
  only (the project controller imports only the pure
  :mod:`seestar_controller.store` and :mod:`.state`), fully unit-testable
  headless; a subprocess test enforces the boundary.
"""

from .connection import (
    CONNECTION_LOST_EVENT,
    LIFECYCLE_EVENTS,
    RECONNECTED_EVENT,
    RECONNECTING_EVENT,
    ConnectionController,
    ConnectionListener,
    ConnectionSnapshot,
    ConnectionStateError,
    ConnectionStatus,
    DeviceFactory,
    InvokeOnMain,
    default_device_factory,
    describe_scope_state,
)
from .mode import (
    OFFLINE_BANNER_TITLE,
    OFFLINE_PREVIEW_LABEL,
    OFFLINE_SCOPE_TOOLTIP,
    SCOPE_ACTIONS,
    AppMode,
    ModeController,
    ModeListener,
    UnknownScopeActionError,
)
from .notifications import (
    CONNECTION_SOURCE,
    DEFAULT_LOG_CAPACITY,
    DEVICE_EVENTS,
    SCOPE_ERROR_EVENT,
    STACK_EVENT,
    STACK_FINISHED_EVENT,
    EventSubscribe,
    Notification,
    NotificationBus,
    NotificationController,
    NotificationListener,
    NotificationSeverity,
    default_event_subscribe,
)
from .project_controller import (
    ProjectController,
    ProjectEvent,
    ProjectListener,
)
from .recent import (
    DEFAULT_RECENT_CAP,
    RECENT_FILE_NAME,
    RECENT_PATH_ENV_VAR,
    RECENT_SCHEMA_VERSION,
    RecentEntry,
    RecentListener,
    RecentProjects,
    RecentProjectsError,
    default_recent_path,
    load_recent,
    record_recent,
    resolve_recent_path,
    save_recent,
)
from .settings import (
    SettingsController,
    SettingsFieldError,
    SettingsListener,
    flag_settings,
    validate_settings,
)
from .state import (
    DEFAULT_COMP_SEARCH_RADIUS_DEG,
    DEFAULT_CONFIG_DIR,
    DEFAULT_DARK_THEME,
    DEFAULT_KEY_PATH,
    DEFAULT_PROJECT_ROOT,
    DEFAULT_SETTINGS,
    DEFAULT_VIEW_ID,
    DEFAULT_WINDOW_HEIGHT,
    DEFAULT_WINDOW_WIDTH,
    EDITABLE_SETTINGS_KEYS,
    MAX_COMP_SEARCH_RADIUS_DEG,
    MAX_WINDOW_COORD,
    MAX_WINDOW_SIZE,
    MIN_WINDOW_SIZE,
    SETTINGS_FILE_NAME,
    SETTINGS_KEYS,
    SETTINGS_PATH_ENV_VAR,
    SETTINGS_SCHEMA_VERSION,
    SITE_SETTINGS_KEYS,
    VIEW_IDS,
    VIEWS,
    AppState,
    SettingsValidationError,
    UIStateError,
    UnknownViewError,
    View,
    default_settings_path,
    load_state,
    resolve_settings_path,
    validate_comp_search_radius,
    validate_last_project,
    validate_path_setting,
    validate_scope_ip,
    view_by_id,
)

__all__ = [
    "CONNECTION_LOST_EVENT",
    "CONNECTION_SOURCE",
    "DEFAULT_COMP_SEARCH_RADIUS_DEG",
    "DEFAULT_CONFIG_DIR",
    "DEFAULT_DARK_THEME",
    "DEFAULT_KEY_PATH",
    "DEFAULT_LOG_CAPACITY",
    "DEFAULT_PROJECT_ROOT",
    "DEFAULT_RECENT_CAP",
    "DEFAULT_SETTINGS",
    "DEFAULT_VIEW_ID",
    "DEFAULT_WINDOW_HEIGHT",
    "DEFAULT_WINDOW_WIDTH",
    "DEVICE_EVENTS",
    "EDITABLE_SETTINGS_KEYS",
    "LIFECYCLE_EVENTS",
    "MAX_COMP_SEARCH_RADIUS_DEG",
    "MAX_WINDOW_COORD",
    "MAX_WINDOW_SIZE",
    "MIN_WINDOW_SIZE",
    "OFFLINE_BANNER_TITLE",
    "OFFLINE_PREVIEW_LABEL",
    "OFFLINE_SCOPE_TOOLTIP",
    "RECENT_FILE_NAME",
    "RECENT_PATH_ENV_VAR",
    "RECENT_SCHEMA_VERSION",
    "RECONNECTED_EVENT",
    "RECONNECTING_EVENT",
    "SCOPE_ACTIONS",
    "SCOPE_ERROR_EVENT",
    "SETTINGS_FILE_NAME",
    "SETTINGS_KEYS",
    "SETTINGS_PATH_ENV_VAR",
    "SETTINGS_SCHEMA_VERSION",
    "SITE_SETTINGS_KEYS",
    "STACK_EVENT",
    "STACK_FINISHED_EVENT",
    "VIEWS",
    "VIEW_IDS",
    "AppMode",
    "AppState",
    "ConnectionController",
    "ConnectionListener",
    "ConnectionSnapshot",
    "ConnectionStateError",
    "ConnectionStatus",
    "DeviceFactory",
    "EventSubscribe",
    "InvokeOnMain",
    "ModeController",
    "ModeListener",
    "Notification",
    "NotificationBus",
    "NotificationController",
    "NotificationListener",
    "NotificationSeverity",
    "ProjectController",
    "ProjectEvent",
    "ProjectListener",
    "RecentEntry",
    "RecentListener",
    "RecentProjects",
    "RecentProjectsError",
    "SettingsController",
    "SettingsFieldError",
    "SettingsListener",
    "SettingsValidationError",
    "UIStateError",
    "UnknownScopeActionError",
    "UnknownViewError",
    "View",
    "default_device_factory",
    "default_event_subscribe",
    "default_recent_path",
    "default_settings_path",
    "describe_scope_state",
    "flag_settings",
    "load_recent",
    "load_state",
    "record_recent",
    "resolve_recent_path",
    "resolve_settings_path",
    "save_recent",
    "validate_comp_search_radius",
    "validate_last_project",
    "validate_path_setting",
    "validate_scope_ip",
    "validate_settings",
    "view_by_id",
]
