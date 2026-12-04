"""The PySide6 (Qt for Python) desktop shell — the widget layer of the
pyside6-migration (``.scratch/pyside6-migration/spec.md``, ticket 01).

This package is the PySide6 counterpart of the legacy GTK4/libadwaita
:mod:`seestar_controller.ui` package, which stays in the tree until the
follow-up migration tickets port the remaining views (then GTK is removed).

- **Widget layer (this package)** — :mod:`.app` (the ``QApplication`` +
  main window: top toolbar with the connection panel + notifications button,
  sidebar navigation over a ``QStackedWidget``, toast area, settings-dialog
  hook point, geometry save/restore through the pure
  :mod:`seestar_controller.ui.state`), :mod:`.views` (the view factory — the
  Observe page is real, the other pages are placeholders until their
  follow-up tickets), :mod:`.toast` (the toast presenter bridging the pure
  :mod:`seestar_controller.ui.notifications.NotificationBus` to Qt),
  :mod:`.settings_dialog` (the settings dialog bound to the pure
  :class:`~seestar_controller.ui.settings.SettingsController`),
  :mod:`.connection_panel` and :mod:`.notification_log` (pyside6-migration
  ticket 02: the ports of the GTK header connection panel and notification
  log dialog, driven by the pure
  :mod:`seestar_controller.ui.connection` /
  :mod:`seestar_controller.ui.notifications`),
  :mod:`.observe_view` and :mod:`.queue_editor` (the ported Observe view +
  plan-queue editor, driven by the pure
  :mod:`seestar_controller.observing` controllers), :mod:`.viewer` and
  :mod:`.enhance_view` (pyside6-migration ticket 03: the ported Enhance-view
  image viewer with zoom/pan + the enhance editor — sliders, undo/redo,
  presets, export buttons, and the astrometry solve panel — driven by the
  pure :mod:`seestar_controller.enhance` controllers plus the pure
  :mod:`seestar_controller.astrometry` / :mod:`seestar_controller.gaia`
  controllers). These modules import
  ``PySide6`` at module top — they are re-exported here **lazily** (PEP 562
  ``__getattr__``), so ``import seestar_controller.qt`` never imports Qt and
  the CLI works without the ``gui`` extra.

- **Pure layer (unchanged)** — everything under :mod:`seestar_controller`
  outside the widget modules (``link``, ``store``, the pure parts of
  ``observing``, ``visibility``, ``ui.state`` / ``ui.settings`` /
  ``ui.connection`` / ``ui.notifications`` / …) stays toolkit-free: it
  imports neither ``gi`` nor ``PySide6``, enforced by
  ``tests/test_pyside6_boundary.py``.

Install the GUI with ``uv sync --extra gui`` (pure pip — PySide6 ships
official manylinux wheels covering CPython 3.14; no system packages needed
to install) and launch with ``seestar-controller gui``. Widget tests run
headless with ``QT_QPA_PLATFORM=offscreen`` (set in ``tests/conftest.py``)
and skip via ``pytest.importorskip("PySide6")`` when the extra is absent.
"""

#: Widget-layer names re-exported lazily (importing the modules pulls in
#: ``PySide6`` — only the ``gui`` entry point does).
_WIDGET_EXPORTS = {
    "SeestarQtApplication": "app",
    "SeestarWindow": "app",
    "apply_dark_theme": "app",
    "main": "app",
    "run": "app",
    "ConnectionPanel": "connection_panel",
    "EnhanceEditor": "enhance_view",
    "EnhancePage": "enhance_view",
    "SolvePanel": "enhance_view",
    "ImageCanvas": "viewer",
    "ImageViewer": "viewer",
    "EntryListWidget": "viewer",
    "NotificationLogDialog": "notification_log",
    "ObserveView": "observe_view",
    "QueueEditor": "queue_editor",
    "SettingsDialog": "settings_dialog",
    "NotificationToasts": "toast",
    "ToastArea": "toast",
    "PlaceholderView": "views",
    "build_view": "views",
}


def __getattr__(name: str):
    if name in _WIDGET_EXPORTS:
        from importlib import import_module

        module = import_module(f".{_WIDGET_EXPORTS[name]}", __name__)
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ConnectionPanel",
    "EnhanceEditor",
    "EnhancePage",
    "EntryListWidget",
    "ImageCanvas",
    "ImageViewer",
    "NotificationLogDialog",
    "NotificationToasts",
    "ObserveView",
    "PlaceholderView",
    "QueueEditor",
    "SeestarQtApplication",
    "SeestarWindow",
    "SettingsDialog",
    "SolvePanel",
    "ToastArea",
    "apply_dark_theme",
    "build_view",
    "main",
    "run",
]
