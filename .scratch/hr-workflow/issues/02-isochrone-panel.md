# 02: isochrone overlay panel on the H-R diagram page

**Status:** fixed (merged to master)

**Type:** task

The pure layer already supports the isochrone overlay end-to-end (PARSEC
fetch + disk cache + bundled fallback grid, per-project persisted
age/[Fe/H]/distance-modulus via `store.isochrone`), and the H-R page renders
`snapshot.overlay` on the CMD and H-R pages — but nothing in the GUI sets
the params, so the overlay only appears after a headless `set_isochrone_params`
call.

Implement:

1. Pure (`hr_diagram/controller.py`): `HrDiagramController.set_isochrone_params(
   age, feh, dist_mod)` — validate via `check_isochrone_params`, persist via the
   store, rebuild the overlay, notify; keeps the current selection. Raises
   `HrError` on bad values / no project.
2. Qt (`qt/hr_diagram_view.py`): an isochrone row on the H-R page — "Isochrone"
   checkbox (local overlay visibility), log-age / [Fe/H] / dist-mod spins
   (validated ranges, initialized from `snapshot.params`); spin changes run
   `set_isochrone_params` on a worker thread and the pages re-render with the
   overlay; the checkbox toggles the overlay locally.
3. Tests: controller persist+overlay+errors; widget spin->persist->re-render,
   checkbox toggle, spin init from persisted params.
