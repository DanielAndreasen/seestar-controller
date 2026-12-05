# 07: Qt widget tests never call show() on pages — showEvent-time crashes (issue 01) are invisible to the suite

**Severity:** minor (test-coverage gap). The 296 qt/gui tests pass while the app segfaults on first show of the Lightcurve page, because no test shows a page (`QStackedLayout::setCurrentIndex` triggers `showEvent` only on real show). Add a smoke test that shows each sidebar page (offscreen) and asserts no exception/segfault.

**Evidence:** `.scratch/qa-smoke/report.md` §1 note.

**Status:** fixed in 75a65ac (merged to master; covered by the new page-show smoke tests from issue 01)
