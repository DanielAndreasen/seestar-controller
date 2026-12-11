# hr-workflow: guided H-R diagram workflow

User report: creating an H-R diagram from a stacked frame requires jumping
between tabs — Projects (Stack subs), Enhance (open stack, Solve,
Cross-match overlay Run), then the H-R diagram page whose stack dropdown
only lists already cross-matched stacks and whose empty state is a dead
"No cross-matched stack selected".

Goal: the H-R diagram page becomes the single place for the
stack -> cross-match -> diagram pipeline.

1. The stack dropdown lists ALL frames of the open project (stacks first),
   each labeled with its cross-match status ("N matched" vs
   "not cross-matched").
2. Selecting a frame without a persisted cross-match shows an inline
   prepare panel on the H-R page (match radius, Gaia G limit,
   "Cross-match with Gaia" button) driving the shared CrossmatchController
   standalone (select_stack + run_crossmatch). On success the H-R
   controller refreshes and auto-selects the frame -> plots immediately.
   A missing WCS surfaces the existing error plus a hint to solve the
   frame in the Enhance page.
3. Actionable empty states: no project -> "open a project in Projects"
   (with a button switching to the Projects view); project without
   stacks -> "create one with Stack subs in the Projects view"; stacks
   but none cross-matched -> first stack auto-selected + prepare panel.

Stacking itself stays in the Projects view (session-level data
management); the H-R page just points there when there is nothing to
plot yet.
