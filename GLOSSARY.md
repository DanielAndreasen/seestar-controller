# GLOSSARY.md

Canonical vocabulary for the Seestar Controller project. No implementation details here.

- **Scope** — the Seestar S50 unit standing in the garden.
- **Link** — the control connection to the scope: JSON-RPC on TCP :4700 plus image sockets :4800 (tele) and :4804 (wide).
- **Preview** — the live image stream of the current target from the scope.
- **Sub-frame** — one individual exposure frame (10 s, linear, unstretched). The unit of photometry.
- **Stack** — the stacked FITS image the scope produces. Used for preview/enhancement, not for photometry.
- **Plan (queue)** — the ordered list of targets for one night.
- **Planning mode** — the plan as a timed job schedule: every queue entry carries a per-job duration, each job gets an estimated start→end clock time from the editable plan start (default now) plus a fixed per-job slew overhead, the schedule is clamped at the sunrise of the default location (jobs past sunrise shortened/dropped with a warning), and execution is app-orchestrated (per job goto → entry exposure/gain → stack for the duration → next, hard-stopped at sunrise) ending with park → `ScopeHome` → power off (`pi_shutdown`).
- **Project** — an on-disk observing campaign for one target: a directory holding its database, frames, stacks, and lightcurve. Accumulates across nights.
- **Session** — one night's observing run within a project.
- **Target star** — the (usually variable) star whose brightness is monitored.
- **Comparison star (comp)** — a standard star used as reference. The **comp ensemble** is the average of all selected comps.
- **Measurement** — one differential magnitude data point (target minus comp ensemble) at a point in time.
- **Lightcurve** — the series of measurements over time, across all sessions of a project.
- **Period** — the variability period of the target star, found automatically or given manually.
- **Fold** — phase-folding the lightcurve by a period to cover the full curve with one cycle.
- **Enhance** — non-destructive image processing applied to a stack (stretch, denoise, sharpen, white balance, background subtraction).
- **Filter (LP)** — the scope's internal motorized 3-slot filter wheel: slot 0 dark, slot 1 UV/IR-cut ("IRCUT", broadband), slot 2 the dual-band light-pollution filter ("LP", OIII 30 nm / Hα 20 nm). Moved via `set_setting {"stack_lenhance"}` / `set_wheel_position`, only while the scope is idle. Distinct from the hand-mounted solar filter.
- **Location** — a named observing site (latitude, longitude, elevation, timezone) stored in Settings; several can be kept (e.g. home and a dark-sky trip). The **default location** is the one the night is anchored at — changeable at any time when travelling.
- **Weather log** — the per-session meteorological observations (temperature, humidity, wind, …) recorded while a session is open: polled from Open-Meteo at the default location every 5 minutes (or on demand / hand-entered when offline) and stored one row per sample in the project's `weather_log` table; the latest values show on the Observe tab.
