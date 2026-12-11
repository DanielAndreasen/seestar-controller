# 05: the bundled fallback isochrone grid has no giant / asymptotic branch

**Status:** fixed (merged to master)

**Type:** task

User report: the isochrone overlay only shows the diagonal main sequence; it
does not fit the horizontal (giant/clump) data in the H-R diagram. Inspection
of `isochrone_fallback.json`: every entry is a straight 48-point diagonal —
no red-giant / asymptotic branch hook at the bright end. (The PARSEC fetch is
not phase-filtered; the symptom is the offline/fallback path.)

Implement:

1. Regenerate `isochrone_fallback.json`: keep the 48 main-sequence points
   per entry and append a synthetic 8-point giant/asymptotic branch starting
   at the turnoff (brightest MS point), extending redder (bp_rp += 0.22/step)
   at nearly constant abs_g (+= 0.05/step). Order each entry along the
   evolutionary path (MS faint->bright, then the branch) so the overlay
   polyline draws MS + branch correctly.
2. Document the synthetic branch in `load_fallback_grid`'s docstring.
3. Update the count assertions (48 -> 56) in test_hr_isochrone.py and add a
   shape test: each entry has >= 6 points with abs_g within 0.6 mag of the
   entry's brightest and bp_rp at least 0.5 redder than the turnoff.
