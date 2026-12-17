# 01: navigation skeleton + toolbar strip

**What to build:** the app opens with the new grouped sidebar — Status, Projects, Plan, Image ▸ (Stacking, Solve & cross-match, Enhance), Science ▸ (Photometry, Lightcurve, Astrometry, H-R diagram) — group headers non-selectable, pages switch via the existing view factory. Existing pages are relabeled/re-homed with stable ids (observe → "Plan", astrometry → Image "Solve & cross-match", enhance → Image "Enhance"); genuinely new pages (status, stacking, movers) are placeholder pages for now. The toolbar gains a strip with the current project name and, when connected, scope stats (temperature, battery/charging) next to Notifications + Settings.

**Blocked by:** None (can start immediately)

**Status:** fixed (merged to master)

- [ ] Sidebar shows the five top-level entries and both group headers, headers not selectable
- [ ] Selecting any entry switches the stacked page and round-trips through app state
- [ ] Toolbar strip shows current project and scope stats when connected, project only when not
- [ ] Headless widget tests cover rows/labels/groups, selection, and the strip; full suite green
