# Spec: ui-layout — top-level navigation redesign

Status: completed — all 7 issues implemented, reviewed (PASS) and merged to master

## Problem Statement

The current sidebar (Observe, Enhance, Photometry, Lightcurve, H-R diagram,
Projects, Astrometry) mixes scope state, project management, night planning,
image preparation and science in one flat list. The user has to jump between
tabs to, e.g., stack a session, cross-match it, and plot an H-R diagram.
The layout should follow the night workflow: check the scope, pick the
project, plan the night, prepare images, then do science.

## Solution

A grouped sidebar in workflow order — Status, Projects, Plan, Image
(Stacking, Solve & cross-match, Enhance), Science (Photometry, Lightcurve,
Astrometry, H-R diagram) — with a toolbar strip showing the current project
and key scope stats (temperature, battery/charging) when connected. Status is
passive (connection, live preview, scope stats, weather, dew-heater/filter
toggles, read-only plan preview); Plan absorbs the old Observe page (queue,
resolve, finding charts, altitude-through-night timeline, night execution,
session log, drift plot); Image prepares the project's frames (stack, solve,
cross-match, enhance; stored frame rows open in Image > Enhance); Science
groups the analysis pages (Movers tab moves to Astrometry). The H-R page's
guided empty states point at Image > Stacking instead of Projects.

## User Stories

1. As a user, I want a Status page showing connection state, live preview, scope temperature, battery/charging, latest weather and scope toggles (dew heater, filter wheel), so that I know the scope and environment are healthy before planning.
2. As a user, I want the current project and key scope stats always visible in the toolbar when connected, so that I know what I am working on and whether the scope is charging.
3. As a user, I want a read-only preview of the plan/queue on the Status page, so that I can check tonight's targets at a glance.
4. As a user, I want Projects to manage projects only (create/open/import/delete, session browsing, session report), so that project management is uncluttered.
5. As a user, I want a Plan page with the queue editor, target resolve, finding charts, the altitude-through-the-night plot, and night execution controls, so that planning and running the night live in one place.
6. As a user, I want finding charts (field image around a resolved target) in Plan, so that I can confirm pointing.
7. As a user, I want Image > Stacking to stack subs / stitch mosaics per project and session (moved out of Projects), so that data preparation starts from the project.
8. As a user, I want Image > Solve & cross-match to solve WCS and cross-match stacks or individual sub-frames, so that preparation is one page.
9. As a user, I want Image > Enhance for the viewer + non-destructive editor, and stored frame rows to open there, so that browsing and editing a frame is one click.
10. As a user, I want Science pages (Photometry, Lightcurve, Astrometry, H-R diagram) grouped under a Science header, so that analysis is separated from preparation.
11. As a user, I want the Movers overlay on the Science > Astrometry page, so that moving-object hunting lives with astrometry.
12. As a user, I want the H-R diagram page to keep its guided stack -> cross-match -> plot workflow, with empty states pointing at Image > Stacking, so that age determination needs no tab-hopping.
13. As a user, I want group headers in the sidebar to be non-selectable labels, so that the structure is clear without extra pages.
14. As a user, I want the toolbar to keep only Notifications and Settings besides the project/scope strip, so that connection controls live on Status.

## Implementation Decisions

- The Qt navigation registry becomes a grouped structure (group label + views);
  group headers render as disabled sidebar rows. Existing pure-layer view
  ids stay stable where a page is re-homed (observe -> Plan, astrometry ->
  Image > Solve & cross-match, enhance -> Image > Enhance); new ids only for
  genuinely new pages (status, stacking, movers).
- The sidebar and toolbar strip live in the window shell; pages are built by
  the existing view factory, which gains entries for the new ids (placeholder
  pages first, content moved in later tickets).
- Content moves are staged: Status content (connection panel, preview,
  weather, toggles, queue preview) moves from the toolbar/Observe;
  stacking actions move from Projects to Image > Stacking; the standalone
  solve page joins Image; Movers moves from the Photometry page to Science >
  Astrometry; the H-R page's empty-state pointers retarget to Image > Stacking.
- Preview lives on Status only, including during a running night.
- Toolbar strip reads the connection controller's scope state (telemetry:
  SoC/sensor temperature, battery level and charging state) and the project
  controller's current project.

## Testing Decisions

- Good test = navigation behavior, not pixels: sidebar rows/labels/groups,
  selection round-trip through the app state, toolbar strip text with a fake
  connection/project controller. Highest seam: the Qt navigation layer
  (view registry + window sidebar/toolbar), exercised by the existing
  headless widget tests (offscreen QApplication, pump/wait_until helpers).
- Page content moves are covered by each page's existing widget tests plus
  updated pointer assertions (H-R empty state, frame-row target page).
- Pure layer unchanged except new view ids; state tests cover id validity.

## Out of Scope

- The finding-chart renderer itself beyond a small Plan panel (no new catalog
  source; reuse the existing resolve/catalog path).
- Theming, window management, mobile layouts.
- Any change to the science controllers' logic (pure re-homing of pages).

## Further Notes

Design was grilled with the user and confirmed (see session history); the
one-line layout is: Status, Projects, Plan, Image > (Stacking, Solve &
cross-match, Enhance), Science > (Photometry, Lightcurve, Astrometry, H-R).
