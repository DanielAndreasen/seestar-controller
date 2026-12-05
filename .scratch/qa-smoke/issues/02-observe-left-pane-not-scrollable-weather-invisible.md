# 02: Weather (and scope-status/queue) groups invisible at normal window sizes — Observe left pane has no scroll area + window min-size 1244x1662

**Severity:** major (reported by user: "can't see the weather information").

**Repro/measurement (offscreen, default 1280x800):** window `minimumSizeHint` is 1244x1662 (QStackedWidget max includes the hidden Observe page; Observe page alone needs 938x1529), so real displays clamp and squeeze. Left pane (plain widget in a QSplitter, `qt/observe_view.py:650-655`, built at 695+) has NO QScrollArea (the sections below the splitter do, 673-681). Weather group (`observe_view.py:883`) squeezed to 69 px; all 9 weather row labels `height()==0`, `visibleRegion()==(0,0,0,0)` — fully invisible; Scope-status and QueueEditor also squeezed to 70 px.

**Data gating is fine:** rows show "—" and buttons disabled until a session is open; manual entry + Log now verified working once a session is open (logged to weather_log, readout updates; clean status when no location set).

**Suspected:** `qt/observe_view.py:883`, 650-701; min-size propagation in `qt/app.py`.

**Evidence:** `.scratch/qa-smoke/report.md` §2.

**Status:** fixed in d314d46 (branch wt/qa-02-layout, local only — not merged)
