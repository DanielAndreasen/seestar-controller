# 06: LightcurveView/PeriodView _marshal lack the try/except RuntimeError destroyed-widget guard (crash risk on close)

**Severity:** major (latent crash — same unguarded-exception-in-slot pattern as issue 01's segfault). `qt/lightcurve_view.py:659` and `qt/period_view.py:644` `_marshal` have no guard (contrast `qt/observe_view.py:1613-1631`). Proven: after destroying a LightcurvePage, a queued worker callback raised `RuntimeError: libshiboken: Internal C++ object ... already deleted` at `lightcurve_view.py:692` and `period_view.py:522/696`. Printed in this PySide6 6.12.1 build, but a crash risk on window close with queued callbacks.

**Evidence:** `.scratch/qa-smoke/report.md` §6; also noted in pyside6-migration ticket 06 comments.

**Status:** fixed in 81608c3 on branch wt/qa-06-marshal-guard (local only, not merged) — try/except RuntimeError destroyed-widget guard added to LightcurveView._marshal and PeriodView._marshal plus every other unguarded qt _marshal / invoke_on_main call site found in the audit (results_view, star_picker, suggestions_panel, enhance_view, viewer, variable_scan_view, observe_view, toast.py); regression tests per fixed file.
