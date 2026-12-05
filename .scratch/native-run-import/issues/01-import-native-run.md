# 01: Import an old run from native scope storage into a project

**What to build:** import flow in the Projects view. Source: a native capture volume/folder (`MyWorks/<Target>/` stacks, `<Target>_sub/` or legacy `<Target>-sub/` subs; files `Light_*` -> sub, `Stacked_*`/`DSO_Stacked_*` -> stack; skip `.jpg`/`_thn.jpg`). Metadata from filename + FITS header (DATE-OBS/EXPTIME/GAIN/OBJECT/RA/DEC/FILTER). One run at a time (bulk walk of all `MyWorks` = optional stretch). Destination chosen at import: existing project or new project. Files are COPIED into `subs/<session>/` / `stacks/<session>/`; each imported run becomes one session (named/dated from the original folder), rows via `store.start_session`/`store_frame`, JD from DATE-OBS; split sessions by timestamp gaps within a target folder. Source stays untouched.

**Blocked by:** None (project-store, sub-frames done).

**Status:** implemented in b05f14f (merged to master)

- [x] Pure importer module (no gi/link): scan, classify, parse FITS headers, session splitting — research: `.scratch/native-import-research/findings.md` §7
- [x] Copy files + write session/frame rows into destination project (existing or new)
- [x] Projects-view UI: pick source folder, pick run, pick destination (existing/new project)
- [x] Tests: synthetic MyWorks fixture (incl. legacy `-sub`), session split, copy, DB rows, JD; no network
- [x] Full suite green; ty/ruff clean
