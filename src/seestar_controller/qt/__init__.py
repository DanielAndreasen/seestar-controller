"""The PySide6 (Qt for Python) desktop shell — the widget layer of the
pyside6-migration (``.scratch/pyside6-migration/spec.md``, ticket 01).

Since pyside6-migration ticket 11 this package IS the whole widget layer —
the legacy GTK4/libadwaita widget modules were deleted; only the pure,
toolkit-free controllers of :mod:`seestar_controller.ui` remain there.

- **Widget layer (this package)** — :mod:`.app` (the ``QApplication`` +
  main window: top toolbar with the project/scope strip + notifications +
  settings buttons (ui-layout ticket 02 moved the connection panel onto the
  Status page),
  sidebar navigation over a ``QStackedWidget``, toast area, settings-dialog
  hook point, geometry save/restore through the pure
  :mod:`seestar_controller.ui.state`), :mod:`.views` (the view factory —
  every pure-layer page is ported as of ticket 12), :mod:`.toast` (the toast presenter bridging the pure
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
  presets, export buttons — driven by the
  pure :mod:`seestar_controller.enhance` controllers; ui-layout ticket 05
  moved the astrometry solve panel and the cross-match overlay off this page
  to the Solve & cross-match page), and :mod:`.photometry_view` + :mod:`.star_picker` +
  :mod:`.suggestions_panel` + :mod:`.results_view` (pyside6-migration ticket
  04: the ported Photometry page — the star picker with the catalog-comps
  panel and the results panel with the per-frame table + the matplotlib
  mag-vs-jd scatter — driven by the pure :mod:`seestar_controller.photometry`
  controllers), and :mod:`.astrometry_view` (pyside6-migration ticket 05:
  the Image ▸ "Solve & cross-match" page — the frame list, the ticket-03
  solve panel, the annotated-image canvas with the WCS overlay, and (since
  ui-layout ticket 05) the Gaia cross-match overlay moved from the Enhance
  page — driven by the pure
  :mod:`seestar_controller.astrometry` solve controller and the pure
  :mod:`seestar_controller.gaia` cross-match controller, both following the
  shared viewer controller), and :mod:`.lightcurve_view` + :mod:`.period_view`
  (pyside6-migration ticket 06: the Lightcurve page — the matplotlib
  mag-vs-JD plot + per-frame table with outlier flagging and the
  periodogram/folded-lightcurve panel — driven by the pure
  :mod:`seestar_controller.analysis` controllers), and
  :mod:`.quality_view` (pyside6-migration ticket 07: the session-quality
  section of the Lightcurve page — the per-frame quality table + the
  per-session summary card + the FWHM / background / airmass matplotlib
  trend plots — driven by the pure
  :mod:`seestar_controller.frame_quality` controller), and
  :mod:`.gaia_overlay_view` + :mod:`.mover_overlay_view` +
  :mod:`.variable_scan_view` + :mod:`.movers_view` (pyside6-migration ticket 08:
  the overlay views — the cross-match overlay panel (of the Image ▸
  "Solve & cross-match" page since ui-layout ticket 05), the Variables tab
  of the Photometry page, and (since ui-layout ticket 07) the Movers overlay
  hosted by the Science ▸ Astrometry page
  :class:`~seestar_controller.qt.movers_view.MoversPage` — image + overlay rendering on
  :class:`~seestar_controller.qt.viewer.ImageCanvas`, driven by the pure
  :mod:`seestar_controller.gaia` / :mod:`seestar_controller.moving_objects`
  / :mod:`seestar_controller.variable_scan` controllers), and
  :mod:`.hr_diagram_view` (pyside6-migration ticket 09: the H-R diagram
  page — the CMD / H-R diagram pages of the selected cross-matched stack
  (pure-rendered PNGs on matplotlib
  :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` canvases,
  isochrone overlay, zoom/pan, click-to-highlight in both directions) next
  to the stack image with the cross-match markers — driven by the pure
  :mod:`seestar_controller.hr_diagram` controller), and
  :mod:`.visibility_view` + the drift plot of :mod:`.astrometry_view` +
  :mod:`.report_panel` + :mod:`.session_log_dialog` (pyside6-migration
  ticket 10: the night-timeline view of the Observe page — the pure
  :mod:`seestar_controller.visibility` timeline/render layers rendered to
  PNG on a matplotlib
  :class:`~matplotlib.backends.backend_qtagg.FigureCanvasQTAgg` canvas with
  the suggested queue order + Apply/Export — driven by the shared plan-queue
  controller and the app state's live settings; the drift plot of the
  Observe page — :class:`~seestar_controller.qt.astrometry_view.DriftPlotView`,
  the pure :func:`~seestar_controller.astrometry.plot.render_drift_png` PNG on
  a matplotlib canvas, driven by the shared pure
  :class:`~seestar_controller.astrometry.DriftController`; and the session
  log dialog with its embedded session-report panel —
  :class:`~seestar_controller.qt.session_log_dialog.SessionLogDialog` over the
  pure :class:`~seestar_controller.observing.capture.SessionCapture` plus
  :class:`~seestar_controller.qt.report_panel.SessionReportPanel` driving the
  pure :mod:`seestar_controller.report` generation on a worker thread). These
  modules
  import ``PySide6`` at module top — they are re-exported here **lazily**
  (PEP 562 ``__getattr__``), so ``import seestar_controller.qt`` never
  imports Qt and the CLI works without the ``gui`` extra.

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
    "AnnotatedImageView": "astrometry_view",
    "AstrometryPage": "astrometry_view",
    "DriftCanvas": "astrometry_view",
    "DriftPlotView": "astrometry_view",
    "ConnectionPanel": "connection_panel",
    "CrossmatchOverlayView": "gaia_overlay_view",
    "EnhanceEditor": "enhance_view",
    "EnhancePage": "enhance_view",
    "SolvePanel": "enhance_view",
    "ImageCanvas": "viewer",
    "ImageViewer": "viewer",
    "EntryListWidget": "viewer",
    "MoverOverlayView": "mover_overlay_view",
    "MoversPage": "movers_view",
    "QtMoversPage": "views",
    "AnalysisPlotCanvas": "lightcurve_view",
    "LightcurveCanvas": "lightcurve_view",
    "LightcurvePage": "lightcurve_view",
    "LightcurveView": "lightcurve_view",
    "FindingChartCanvas": "finding_chart_view",
    "FindingChartView": "finding_chart_view",
    "FoldedCanvas": "period_view",
    "PeriodView": "period_view",
    "PeriodogramCanvas": "period_view",
    "HrDiagramCanvas": "hr_diagram_view",
    "HrDiagramView": "hr_diagram_view",
    "StackImageCanvas": "hr_diagram_view",
    "NotificationLogDialog": "notification_log",
    "ObserveView": "observe_view",
    "PhotometryPage": "photometry_view",
    "PickCanvas": "star_picker",
    "ProjectsView": "projects_view",
    "QtProjectsPage": "views",
    "MagPlotCanvas": "results_view",
    "QueueEditor": "queue_editor",
    "ResultsPanel": "results_view",
    "SessionLogDialog": "session_log_dialog",
    "SessionQualityView": "quality_view",
    "SessionReportPanel": "report_panel",
    "SettingsDialog": "settings_dialog",
    "StarPickerView": "star_picker",
    "SuggestionsPanel": "suggestions_panel",
    "NotificationToasts": "toast",
    "ToastArea": "toast",
    "ToolbarStrip": "toolbar_strip",
    "TimelineCanvas": "visibility_view",
    "TrendPlot": "quality_view",
    "VariableScanView": "variable_scan_view",
    "VisibilityView": "visibility_view",
    "NavGroup": "views",
    "NAVIGATION": "views",
    "PlaceholderView": "views",
    "QT_VIEWS": "views",
    "build_view": "views",
}


def __getattr__(name: str):
    if name in _WIDGET_EXPORTS:
        from importlib import import_module

        module = import_module(f".{_WIDGET_EXPORTS[name]}", __name__)
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "NAVIGATION",
    "QT_VIEWS",
    "AnalysisPlotCanvas",
    "AnnotatedImageView",
    "AstrometryPage",
    "ConnectionPanel",
    "CrossmatchOverlayView",
    "DriftCanvas",
    "DriftPlotView",
    "EnhanceEditor",
    "EnhancePage",
    "EntryListWidget",
    "FindingChartCanvas",
    "FindingChartView",
    "FoldedCanvas",
    "HrDiagramCanvas",
    "HrDiagramView",
    "ImageCanvas",
    "ImageViewer",
    "LightcurveCanvas",
    "LightcurvePage",
    "LightcurveView",
    "MagPlotCanvas",
    "MoverOverlayView",
    "MoversPage",
    "NavGroup",
    "NotificationLogDialog",
    "NotificationToasts",
    "ObserveView",
    "PeriodView",
    "PeriodogramCanvas",
    "PhotometryPage",
    "PickCanvas",
    "PlaceholderView",
    "QueueEditor",
    "ResultsPanel",
    "SeestarQtApplication",
    "SeestarWindow",
    "SessionLogDialog",
    "SessionQualityView",
    "SessionReportPanel",
    "SettingsDialog",
    "SolvePanel",
    "StackImageCanvas",
    "StarPickerView",
    "SuggestionsPanel",
    "TimelineCanvas",
    "ToastArea",
    "ToolbarStrip",
    "TrendPlot",
    "VariableScanView",
    "VisibilityView",
    "apply_dark_theme",
    "build_view",
    "main",
    "run",
]
