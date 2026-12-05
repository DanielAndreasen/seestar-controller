# 01: Clicking Lightcurve segfaults — TrendPlot.window property shadows QWidget.window()

**Severity:** crash, consistent (7/7 offscreen runs, SIGSEGV RC=139).

**Repro:** boot `seestar-controller gui`, click sidebar row "lightcurve". faulthandler shows the crash in `qt/app.py:1151 _on_sidebar_changed -> QStackedLayout::setCurrentIndex` during first show; bisected to `SessionQualityView` alone: `TrendPlot` standalone raises `TypeError: Error calling Python override of QWidget::showEvent(): 'TrendWindow' object is not callable` from matplotlib `backend_qt.py:273` (`self.window().windowHandle()`), and shiboken 6.12.1 segfaults unwinding the failed override. Driver-side proof: `delattr(TrendPlot, "window")` at runtime → page shows fine.

**Root cause:** `src/seestar_controller/qt/quality_view.py:185` — `TrendPlot(FigureCanvasQTAgg)` defines `@property def window(self) -> TrendWindow`, shadowing `QWidget.window()`.

**Evidence:** `.scratch/qa-smoke/report.md` §1. Note: widget tests never `show()` pages, so the suite is green despite this.

**Status:** fixed in 75a65ac (merged to master)
